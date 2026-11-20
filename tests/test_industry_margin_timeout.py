"""An observed source cache timeout is retried, never normalized as an empty day."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from empire.features.industry_margin.collector import IndustryMarginCollector
from empire.features.industry_margin.source import transient_query_timeout
from empire.plugins.infra.http import HttpService
from tests.test_http import ErrorRecorder, MemoryPermits
from tests.test_industry_margin import response as valid_response

TIMEOUT = {'ErrorCode':-1009, 'ErrorInfo':'cache语句执行超时', 'hitCache':False}
GROUPS = {'tdx':{'domains':['tdx.com.cn'],'min_interval_ms':1,'total_interval_ms':1}}


@pytest.mark.parametrize('body,expected', [
    (TIMEOUT,True), ({**TIMEOUT,'ResultSets':[]},True),
    ({**TIMEOUT,'ErrorCode':'-1009'},False), ({**TIMEOUT,'ErrorInfo':'unknown'},False),
    ({**TIMEOUT,'ErrorCode':-1005},False), ({**TIMEOUT,'ResultSets':[{}]},False),
    (valid_response([]),False), ([],False),
])
def test_only_verified_cache_timeout_is_retryable(body,expected):
    assert transient_query_timeout(httpx.Response(200,json=body)) is expected
    assert not transient_query_timeout(httpx.Response(200,content=b'{broken'))
    assert not transient_query_timeout(httpx.Response(200,json={**TIMEOUT,'padding':'x'*4096}))


@pytest.mark.parametrize('sequence,budget,success', [
    (['valid'],2,True), (['timeout','valid'],2,True),
    (['503','timeout','valid'],2,True), (['503','timeout','valid'],1,False),
    (['timeout','timeout'],1,False), (['timeout'],0,False),
    (['unknown','valid'],2,False), (['invalid','valid'],2,False),
    (['structure','valid'],2,False),
])
async def test_shared_attempt_budget_preserves_date_and_strict_failures(sequence,budget,success,monkeypatch):
    requests,responses=[],[]
    records=ErrorRecorder()
    records.sanitize_text=str

    def respond(request):
        kind=sequence[len(requests)]
        requests.append(json.loads(request.content)['Params'])
        body=valid_response([]) if kind=='valid' else TIMEOUT if kind in ('timeout','503') else (
            {**TIMEOUT,'ErrorCode':-1005} if kind=='unknown' else {'ErrorCode':0,'ResultSets':[]})
        response=httpx.Response(200,content=b'{bad') if kind=='invalid' else httpx.Response(503 if kind=='503' else 200,json=body)
        responses.append(response)
        return response

    service=HttpService(MemoryPermits(),'test',GROUPS,records=records,transport=httpx.MockTransport(respond))
    collector=IndustryMarginCollector()
    collector.http,collector.records,collector.request_retries=service,records,budget
    collector.ingest=SimpleNamespace(ensure_capacity=AsyncMock())
    monkeypatch.setattr('empire.plugins.infra.http.retry_delay',lambda _:0)
    read=None
    try:
        read=await collector.fetch('2016-01-17')
        if success:
            rows,_=await read.consume()
            assert rows==[] and len(requests)==len(sequence)
        else:
            with pytest.raises(ValueError):
                await read.consume()
            assert len(requests)==(1 if sequence[0] in ('unknown','invalid','structure') else budget+1)
            if sequence[0] not in ('unknown','invalid','structure'):
                assert '不能解释为空记录' in str(records.errors[-1]['error'])
        assert all(params==['1','20160117'] for params in requests)
    finally:
        if read:
            read.close()
        assert all(r.is_closed for r in responses)
        assert service.buffer_budget.used==0 and not service.responses
        await service.close()


async def test_cancel_during_source_timeout_backoff_releases_response_and_budget(monkeypatch):
    reached=asyncio.Event()
    original_sleep=asyncio.sleep
    async def sleep(delay):
        if delay==0.123:
            reached.set()
            await asyncio.Event().wait()
        return await original_sleep(delay)
    responses=[]
    def respond(request):
        response=httpx.Response(200,json=TIMEOUT)
        responses.append(response)
        return response
    service=HttpService(MemoryPermits(),'test',GROUPS,transport=httpx.MockTransport(respond))
    collector=IndustryMarginCollector()
    collector.http=service
    collector.ingest=SimpleNamespace(ensure_capacity=AsyncMock())
    monkeypatch.setattr('empire.plugins.infra.http.retry_delay',lambda _:0.123)
    monkeypatch.setattr('empire.plugins.infra.http.asyncio.sleep',sleep)
    task=asyncio.create_task(collector.fetch('2016-01-17'))
    try:
        await asyncio.wait_for(reached.wait(),3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert all(r.is_closed for r in responses)
        assert service.buffer_budget.used==0 and not service.responses
    finally:
        task.cancel()
        await service.close()
