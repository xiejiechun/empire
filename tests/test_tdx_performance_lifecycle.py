"""Atomic checkpoints, partial-market resume, bounded prefetch and final-only waiting."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from empire.features.performance.collector import PerformanceCollector
from empire.features.performance.contract import KINDS
from empire.features.performance.dataset import PerformanceDataset
from tests.prefetch_source import prefetch_http
from tests.test_tdx_performance import PERIOD, directory, source


def collector(kind, monkeypatch):
    c = PerformanceCollector(kind)
    state = {'revision': 0, 'cursor': {}}
    c.records = SimpleNamespace(sanitize_text=str, add_error=AsyncMock())
    c.query = SimpleNamespace(state=AsyncMock(return_value={}))
    c.query.maintenance_state = c.query.state
    def response(*args, **kwargs):
        params = json.loads(kwargs['content'])['Params']
        if 'cache' in args[1]:
            return httpx.Response(200, json=directory(kind))
        security = params[1] if kind == 'holder_count' else ''
        return httpx.Response(200, json=source(kind, security=security))
    c.http = prefetch_http(request=AsyncMock(side_effect=response), response_policy=lambda _: None)
    async def publish(events, **kw):
        assert kw['expected_revision'] == state['revision']
        state.update(revision=state['revision'] + 1, cursor=kw['cursor'])
        return dict(state)
    async def advance(**kw):
        assert kw['expected_revision'] == state['revision']
        state.update(revision=state['revision'] + 1, cursor=kw['cursor'])
        return dict(state)
    c.ingest = SimpleNamespace(checkpoint=AsyncMock(side_effect=lambda _: dict(state)),
        ensure_capacity=AsyncMock(), publish_page=AsyncMock(side_effect=publish),
        advance_checkpoint=AsyncMock(side_effect=advance), settings={})
    c.confirmation = SimpleNamespace(page_status=AsyncMock(return_value={'status': 'complete'}))
    monkeypatch.setattr('empire.features.performance.collector.quarterly_plan', lambda _: [PERIOD])
    return c, state


@pytest.mark.parametrize('kind', KINDS)
async def test_one_request_per_unit_and_final_wait(kind, monkeypatch):
    c, state = collector(kind, monkeypatch)
    async def confirm(*args):
        assert state['cursor']['phase'] == 'awaiting_archive'
        assert c.ingest.publish_page.await_count == (3 if kind == 'holder_count' else 4)
        return {'status': 'complete'}
    c.confirmation.page_status.side_effect = confirm
    result = await c.execute()
    assert c.http.request.await_count == (3 if kind == 'holder_count' else 2)
    assert result['phase'] == 'complete'
    assert result['collected'] == (4 if kind == 'earnings_quick' else 2)
    assert len(json.dumps(result).encode()) < 2048
    assert c.ingest.publish_page.call_args.args[0][0].raw_payload['unit'] == 'manifest'


async def test_partial_market_cancel_resumes_without_double_chain(monkeypatch):
    c, state = collector('earnings_report', monkeypatch)
    original = c.ingest.publish_page.side_effect
    async def fail(events, **kw):
        if kw['cursor']['page'] == 2:
            raise asyncio.CancelledError()
        return await original(events, **kw)
    c.ingest.publish_page.side_effect = fail
    with pytest.raises(asyncio.CancelledError):
        await c.execute()
    assert state['cursor']['market_index'] == 1 and state['cursor']['index'] == 0
    first = state['cursor']['rolling']
    c.ingest.publish_page.side_effect = original
    result = await c.execute(baseline_revision=state['revision'])
    assert first and result['collected'] == 2 and result['page'] == 4
    assert [call.args[0][0].raw_payload['unit'] for call in c.ingest.publish_page.call_args_list][-3:] == [PERIOD + '|SZ', PERIOD + '|BJ', 'manifest']


async def test_invalid_source_and_capacity_do_not_publish(monkeypatch):
    c, state = collector('earnings_report', monkeypatch)
    original = c.http.request.side_effect
    def broken(*args, **kw):
        if 'cache' in args[1]:
            return original(*args, **kw)
        body = source(c.kind)
        body['ResultSets'][0]['Content'][1] = body['ResultSets'][0]['Content'][0]
        return httpx.Response(200, json=body)
    c.http.request.side_effect = broken
    with pytest.raises(ValueError):
        await c.execute()
    assert state['revision'] == 0 and c.ingest.publish_page.await_count == 0
    c.http.request.side_effect = original
    c.ingest.settings = {'max_page_bytes': 100}
    with pytest.raises(ValueError, match='容量'):
        await c.execute()
    assert state['revision'] == 0


async def test_awaiting_resume_never_downloads(monkeypatch):
    c, state = collector('earnings_report', monkeypatch)
    c.confirmation.page_status.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await c.execute()
    requests = c.http.request.await_count
    c.confirmation.page_status.side_effect = None
    await c.execute(fresh=True, baseline_revision=state['revision'])
    assert c.http.request.await_count == requests


@pytest.mark.parametrize('changed', ['holders', 'average_float', 'name'])
async def test_holder_detail_wins_as_whole_record_without_second_read(monkeypatch, changed):
    c, state = collector('holder_count', monkeypatch)
    original = c.http.request.side_effect
    def divergent(*args, **kw):
        response = original(*args, **kw)
        if json.loads(kw['content'])['Params'][1] == '000001':
            body = response.json()
            field = {'holders': 'T003', 'average_float': 'T004', 'name': 'name'}[changed]
            body['ResultSets'][0]['Content'][0][body['ResultSets'][0]['ColName'].index(field)] = (
                123 if changed == 'holders' else '12.5' if changed == 'average_float' else '历史名称')
            return httpx.Response(200, json=body)
        return response
    c.http.request.side_effect = divergent
    await c.execute()
    events = [call.args[0][0] for call in c.ingest.publish_page.call_args_list]
    rows = PerformanceDataset(c.kind).normalize(events[0])['rows']
    assert rows[0][changed] == (123 if changed == 'holders' else '12.5' if changed == 'average_float' else '历史名称')
    assert c.stats['directory_differences'] == 1
    assert c.http.request.await_count == 3
    assert state['cursor']['phase'] == 'complete'


async def test_holder_missing_latest_date_is_added_without_erasing_history(monkeypatch):
    c, _ = collector('holder_count', monkeypatch)
    original = c.http.request.side_effect
    def newer_directory(*args, **kw):
        response = original(*args, **kw)
        if not json.loads(kw['content'])['Params'][1]:
            body = response.json()
            column = body['ResultSets'][0]['ColName'].index('sT002')
            for row in body['ResultSets'][0]['Content']:
                row[column] = '2026-07-01'
            return httpx.Response(200, json=body)
        return response
    c.http.request.side_effect = newer_directory
    result = await c.execute()
    assert result['collected'] == 4
    assert c.http.request.await_count == 3

@pytest.mark.parametrize('budget, succeeds', [(1, True), (0, False)])
async def test_report_cache_timeout_shares_retry_budget(monkeypatch, budget, succeeds):
    from empire.plugins.infra.http import HttpService
    from tests.test_http import MemoryPermits

    c, state = collector('earnings_report', monkeypatch)
    attempts = []
    def respond(request):
        attempts.append(request.content)
        body = ({'ErrorCode': -1009, 'ErrorInfo': 'cache语句执行超时', 'hitCache': False}
                if len(attempts) == 1 else source('earnings_report'))
        return httpx.Response(200, json=body)

    groups = {'tdx': {'domains': ['tdx.com.cn'], 'min_interval_ms': 1, 'total_interval_ms': 1}}
    c.http = HttpService(MemoryPermits(), 'test', groups, records=c.records,
                         transport=httpx.MockTransport(respond))
    c.request_retries = budget
    monkeypatch.setattr('empire.plugins.infra.http.retry_delay', lambda attempt: 0)
    try:
        if succeeds:
            rows, total = await c.fetch(PERIOD)
            assert len(rows) == total == 2
            assert attempts == [attempts[0]] * 2
        else:
            with pytest.raises(ValueError, match='-1009.*cache语句执行超时'):
                await c.fetch(PERIOD)
            assert len(attempts) == 1
            assert state == {'revision': 0, 'cursor': {}}
        assert c.http.buffer_budget.used == 0
    finally:
        await c.http.close()
