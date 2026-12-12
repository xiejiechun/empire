"""Forex source semantics, conservative date boundary and SQL-free live task."""
import copy
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from empire.contracts.data import make_envelope
from empire.core.time import CHINA
from empire.features.fx import chart
from empire.features.fx.collector import FxDailyCollector
from empire.features.fx.contract import DAILY_JOB, DATASET, LIVE_JOB, number
from empire.features.fx.dataset import fingerprint_plan, normalize
from empire.features.fx.live import FxLiveCollector
from empire.features.fx.source import closed_through, realtime
from tests.prefetch_source import prefetch_http
from tests.test_yuanhang_indices import configured as index_collector

CODE = 'USDCNH'
ROWS = [['2025-12-30', '6', '7', '5', '6.5'], ['2025-12-31', '6.5', '8', '6', '7'],
        ['2026-01-02', '7', '8', '6', '7.5']]
NOW = datetime(2026, 11, 10, 9, tzinfo=CHINA)
OLD = ['2026-11-09', '6.6703', '6.67434', '6.66984', '6.67131']
CLOSED = ['2026-11-09', '6.6703', '6.67434', '6.66925', '6.66945']


def live_source(code=CODE, **changes):
    items = {'5': code, 'marketid': '97', '10': '6.75000', '7': '6.74', '8': '6.8',
             '9': '6.7', '6': '6.74', 'time': '2026-01-03 09:00:00 北京时间', 'updateTime': '2026-01-03 05:59'}
    items.update(changes)
    return f'quotebridge_v4_realhead_wh_{code}_last({json.dumps(dict(items=items))})'


def envelope(rows=None, year=2025, mode='full', **changes):
    payload = dict(page=1, code=CODE, year=year, mode=mode, source_count=2,
        start=ROWS[0][0], end=ROWS[-1][0], rows=copy.deepcopy(ROWS[:2] if rows is None else rows))
    payload.update(changes)
    return make_envelope(source='ths', dataset=DATASET, business_key=f'{CODE}:{year}',
        job_key=DAILY_JOB, batch_id='fx-test', run_id='fx-test', payload=payload)


def collector():
    c, helper = FxDailyCollector(), index_collector()
    c.ingest, c.records, c.confirmation = helper.ingest, helper.records, helper.confirmation
    c.selected_codes = [CODE]
    c.query = SimpleNamespace(inventory=AsyncMock(return_value={CODE: {}}))
    c.http = prefetch_http(request=AsyncMock(side_effect=AssertionError('daily requested web quotes')))
    return c


@pytest.mark.parametrize('stamp,expected', [('2026-01-01T08:59:59+08:00', '2025-12-30'),
    ('2026-01-01T09:00:00+08:00', '2025-12-31'), ('2026-03-08T09:00:00+08:00', '2026-03-07'),
    ('2026-11-01T09:00:00+08:00', '2026-10-31')])
def test_boundary_is_source_labels_without_a_share_or_dst_calendar(stamp, expected):
    assert closed_through(datetime.fromisoformat(stamp)) == expected


def test_live_envelopes_rejected_and_fingerprint_has_no_run_identity():
    e = envelope()
    assert fingerprint_plan(e, normalize(e)) == fingerprint_plan(e.model_copy(update={'batch_id': 'other'}), normalize(e))
    with pytest.raises(ValueError, match='实时任务'):
        normalize(e.model_copy(update={'job_key': LIVE_JOB}))


async def test_daily_enqueues_all_years_before_archive_wait_and_recovery(monkeypatch):
    c = collector()
    native = AsyncMock(return_value=ROWS)
    monkeypatch.setattr(chart, 'fetch_chart', native)
    async def confirm(*args):
        assert len(c.ingest.events) == 2
        return {'status': 'complete'}
    c.confirmation.page_status.side_effect = confirm
    result = await c.execute()
    assert result['collected'] == 3 and native.await_count == 1
    c.http.request.assert_not_awaited()
    assert c.ingest.events[0].raw_payload['year'] == 2025


async def test_live_does_not_use_checkpoints_or_archival_or_sql():
    c, helper = FxLiveCollector(), collector()
    c.selected_codes = [CODE]
    c.http = prefetch_http(request=AsyncMock(return_value=httpx.Response(200, content=live_source().encode())), response_policy=lambda _: None)
    c.records = helper.records
    c.store = SimpleNamespace(save=AsyncMock())
    class Admission:
        stats = {}
        ensure_capacity = AsyncMock()
        async def capacity_status(self):
            return {'blocked': False}
        async def publish_volatile(self, project, commit):
            assert project == 'ths-fx-live'
            return await commit()
    c.ingest = Admission()
    assert await c.checkpoint_revision() == 0
    result = await c.execute()
    assert result['storage'] == 'redis_only' and c.store.save.await_count == 1


async def test_interruption_resumes_after_last_enqueued_year_without_waiting_for_it(monkeypatch):
    c = collector()
    monkeypatch.setattr(chart, 'fetch_chart', AsyncMock(return_value=ROWS))
    original = c.publish
    async def interrupted(state, cursor, code, payload, observed):
        if payload['year'] == 2026:
            raise ValueError('one failed year')
        return await original(state, cursor, code, payload, observed)
    monkeypatch.setattr(c, 'publish', interrupted)
    with pytest.raises(ValueError, match='failed year'):
        await c.execute()
    assert len(c.ingest.events) == 1 and c.ingest.state['cursor']['next_year'] == 2026
    c.confirmation.page_status.assert_not_awaited()
    monkeypatch.setattr(c, 'publish', original)
    await c.execute()
    assert [e.raw_payload['year'] for e in c.ingest.events] == [2025, 2026]


@pytest.mark.parametrize('value', ('NaN', '0', '-1', '1e2', '1.00000000001', '10000000000'))
def test_price_precision_rejects_invalid_values(value):
    assert number('6.0000000000') == '6'
    with pytest.raises(ValueError):
        number(value)


def test_realtime_keeps_both_source_times():
    values = realtime(live_source(), CODE, datetime(2026, 1, 3, 9, tzinfo=CHINA))
    assert values['source_time'] != values['source_update_time']
