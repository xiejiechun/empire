"""The real downloader borrows one lease; response close never releases it early."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from empire.plugins.collection.unit_prefetch import DeferredResponse, prefetch_units
from empire.plugins.infra.http import HttpService
from empire.plugins.infra.resources import ByteBudget
from empire.plugins.infra.response_reader import ManagedResponse
from tests.test_cninfo_calendar import collector as calendar


def service():
    http = HttpService(None, 'test', {})
    http.parallelism = AsyncMock(return_value=10)
    size = http.response_policy().reservation_bytes
    http.buffer_budget = ByteBudget(2 * size)
    return http, size


async def test_managed_response_close_keeps_retained_unit_budget_until_ordered_consumption():
    http, size = service()
    c = SimpleNamespace(http=http, stats={})
    responses, used, seen = [], [], []
    async def transport(method, url, **kw):
        original = httpx.Response(200, request=httpx.Request(method, url), json={'url': url})
        response = ManagedResponse(original, original.content)
        responses.append(response)
        return response
    http._request = AsyncMock(side_effect=transport)
    async def fetch(unit, *, reservation):
        response = await http.request('GET', 'https://example.com/' + str(unit),
                                      allowed_domains=('example.com',), reservation=reservation)
        async def consume():
            value = response.json()
            response.close()
            used.append(http.buffer_budget.used)
            return value
        return DeferredResponse(response, consume)
    try:
        async with prefetch_units(c, list(range(5)), fetch, url='https://example.com/',
                                  domains=('example.com',)) as reads:
            async for index, read in reads:
                seen.append((index, (await read.resolve())['url']))
                assert http.buffer_budget.used >= size
        assert [i for i, _ in seen] == list(range(5))
        assert used[0] == http.buffer_budget.peak == 2 * size
        assert http.buffer_budget.used == 0 and not http.responses
        assert all(r.content == b'' for r in responses)
    finally:
        await http.close()


async def test_error_diagnostics_capture_real_managed_body_before_drain():
    c = calendar()
    http, _ = service()
    original = httpx.Response(200, request=httpx.Request('GET', 'https://www.cninfo.com.cn/data/tradeday/getMonthTradeDay'),
                              content=b'{"monthTradeDate":[]}')
    response = ManagedResponse(original, original.content)
    http._request = AsyncMock(return_value=response)
    c.http = http
    try:
        with pytest.raises(ValueError):
            await c.execute()
        c.records.add_error.assert_awaited_once()
        assert c.records.add_error.call_args.kwargs['raw_body'] == original.content
        assert response.content == b'' and not http.responses
        assert http.buffer_budget.used == 0 and c.ingest.state['revision'] == 0
    finally:
        await http.close()


async def test_dependent_page_contract_never_asks_for_parallel_width():
    http, size = service()
    c = SimpleNamespace(http=http, stats={})
    starts = []
    async def fetch(unit, *, reservation):
        starts.append(unit)
        await asyncio.sleep(0)
        return unit
    try:
        async with prefetch_units(c, [0, 1, 2], fetch, url='https://example.com/',
                                  domains=('example.com',), independent=False) as reads:
            async for index, read in reads:
                assert starts == list(range(index + 1))
                assert await read.resolve() == index
                assert http.buffer_budget.used == size
        http.parallelism.assert_not_awaited()
        assert http.buffer_budget.used == 0
    finally:
        await http.close()


@pytest.mark.parametrize("fail_second", [False, True])
async def test_rolling_units_charge_finished_bytes_and_pause_on_error(fail_second):
    http, workspace = service()
    http.parallelism = AsyncMock(return_value=2)
    limit = 1024
    active_bytes = workspace + 9 * limit
    ready_bytes = workspace + 3 * 50
    budget = http.buffer_budget = ByteBudget(2 * active_bytes + ready_bytes)
    collector = SimpleNamespace(http=http, stats={})
    gate = asyncio.Event()
    starts, consumed = [], []

    async def fetch(index, *, reservation):
        starts.append(index)
        assert reservation.owner.size == active_bytes
        if index == 0:
            await gate.wait()
        if index == 1 and fail_second:
            raise ValueError("bad data")
        return bytes(50)

    async def consume():
        async with prefetch_units(collector, range(6), fetch, url='https://example.com/',
                                  domains=('example.com',), retained_bytes=limit, completed_size=len) as reads:
            async for index, read in reads:
                assert len(await read.resolve()) == 50
                consumed.append(index)

    task = asyncio.create_task(consume())
    try:
        field = 'download_failed_pages' if fail_second else 'download_ready_pages'
        async with asyncio.timeout(2):
            while collector.stats.get(field) != (1 if fail_second else 2):
                await asyncio.sleep(0)
        assert not consumed
        if fail_second:
            assert starts == [0, 1] and budget.used == 2 * active_bytes
            gate.set()
            with pytest.raises(ValueError, match="bad data"):
                await task
            assert consumed == [0] and starts == [0, 1]
        else:
            assert starts == [0, 1, 2] and budget.used == active_bytes + 2 * ready_bytes
            assert collector.stats['download_buffer_limited']
            gate.set()
            await asyncio.wait_for(task, 2)
            assert consumed == starts == list(range(6))
        assert budget.used == budget.waiting == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await http.close()


@pytest.mark.parametrize('cancel', [False, True])
async def test_retained_result_budget_is_owned_until_consumption_or_cancellation(cancel):
    http, size = service()
    retained = 1024
    total = size + 3 * retained
    http.buffer_budget = ByteBudget(2 * total)
    c = SimpleNamespace(http=http, stats={})
    started = asyncio.Event()
    reservations = []

    async def fetch(unit, *, reservation):
        reservations.append(reservation)
        assert reservation.size == size
        assert reservation.owner.size == total
        reservation.release()
        assert not reservation.released
        started.set()
        if cancel:
            await asyncio.Event().wait()
        return unit

    async def run():
        async with prefetch_units(c, [0, 1, 2], fetch, url='https://example.com/',
                                  domains=('example.com',), retained_bytes=retained) as reads:
            async for index, read in reads:
                assert await read.resolve() == index
                assert http.buffer_budget.used >= total

    try:
        task = asyncio.create_task(run())
        await asyncio.wait_for(started.wait(), 2)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await asyncio.wait_for(task, 2)
        assert http.buffer_budget.peak == 2 * total
        assert http.buffer_budget.used == 0
        assert all(r.released for r in reservations)
    finally:
        await http.close()
