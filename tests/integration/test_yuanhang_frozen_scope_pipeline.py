"""Changed pool → original batch recovery → archive/query → new pool next round."""
import asyncio
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from empire.features.yuanhang.frozen_scope import decode_scope
from empire.sources.yuanhang_history import CapitalPoint, FinancialHistory
from tests.integration.test_yuanhang_archive import native, pytestmark  # noqa: F401
from tests.test_yuanhang_payload import bar, snapshot


@pytest.mark.parametrize('financial,failed_page', [(False, 2), (False, 5), (True, 2)])
async def test_pool_replacement_preserves_partial_or_confirmed_prefix_and_cleans_batch(native, financial, failed_page):  # noqa: F811
    manager, prices, q, store, archive = native
    if financial:
        await manager.start('collector.yuanhang_financial')
    c = manager.registry.get('collector.yuanhang_financial') if financial else prices
    original_status = c.confirmation.page_status
    async def status(*args):
        await archive.flush()
        return await original_status(*args)
    c.confirmation.page_status = status
    old = ['605336.SH', '605337.SH']
    new = ['605335.SH', old[1]]
    q.collection_scope = AsyncMock(return_value=(old, '2023-12-31'))
    async def fetch(unit, **kwargs):
        code = unit[0]
        if financial:
            return snapshot(FinancialHistory((), tuple(CapitalPoint(code, date(1999, 1, 1), kind, Decimal('100'))
                for kind in ('circulating', 'free_float', 'total'))))
        return snapshot((bar('2020-10-19', code=code), bar('2022-01-04', code=code)))
    c.fetch = AsyncMock(side_effect=fetch)
    original_publish = c.ingest.publish_page
    batches = []
    async def interrupt(messages, **kwargs):
        if kwargs['cursor']['pages'] == failed_page:
            raise ValueError('fixture publication interruption')
        batches.extend(e.batch_id for e in messages)
        return await original_publish(messages, **kwargs)
    c.ingest.publish_page = interrupt
    try:
        with pytest.raises(ValueError, match='publication interruption'):
            await asyncio.wait_for(c._execute(fresh=True), 30)
    finally:
        c.ingest.publish_page = original_publish
    before = (await c.ingest.checkpoint(c.job_key))['cursor']
    # flush is a bounded work quantum; finish this interrupted prefix rather
    # than assuming one quantum always drains every annual message.
    for _ in range(20):
        await archive.flush()
        if not await store.client.xlen(store.stream):
            break
    assert await q.has_history(old[0], financial=financial)
    assert await store.client.xlen(store.stream) == 0
    q.collection_scope.return_value = (new, '2023-12-31')
    c.fetch.reset_mock()
    result = await asyncio.wait_for(c._execute(), 30)
    assert result['phase'] == 'complete' and result['batch_id'] == before['batch_id']
    assert result['pages'] == len(old) * (1 if financial else 4)
    assert decode_scope((await c.ingest.checkpoint(c.job_key))['cursor']['scope_codes'], result['scope_hash']) == old
    assert [call.args[0][0] for call in c.fetch.await_args_list] == old[before['next_index']:]
    assert set(batches) == {before['batch_id']}
    for code in old:
        assert await q.has_history(code, financial=financial)
        if not financial:
            assert len((await q.prices(code))['rows']) == 2
        else:
            assert (await q.capital_as_of(code, 'total', '2023-12-31'))['shares'] == Decimal('100')
    assert not await q.has_history(new[0], financial=financial)
    assert await store.client.xlen(store.stream) == 0
    c.fetch.reset_mock()
    result = await asyncio.wait_for(c._execute(fresh=True), 30)
    assert result['batch_id'] != before['batch_id'] and result['phase'] == 'complete'
    assert [call.args[0][0] for call in c.fetch.await_args_list] == new
    assert await q.has_history(new[0], financial=financial)
    assert await q.has_history(old[0], financial=financial)  # Removal never deletes its history.
    assert await store.client.xlen(store.stream) == 0


@pytest.mark.parametrize('financial', [False, True])
async def test_stock_published_after_freeze_confirms_exit_without_empty_history(native, monkeypatch, financial):  # noqa: F811
    from types import SimpleNamespace

    import httpx
    from sqlalchemy import text

    from empire.features.yuanhang import collector as module
    from empire.sources.yuanhang_wire import EmptyHistoryResponse
    from tests.test_yuanhang_payload import CODE

    manager, c, q, store, _ = native
    if financial:
        await manager.start('collector.yuanhang_financial')
        c = manager.registry.get('collector.yuanhang_financial')
    c.fetch = module.YuanhangCollector.fetch.__get__(c)
    c.identity.login = AsyncMock(return_value=SimpleNamespace(proxy_code='node-test'))
    assert not await q.removed_from_pool(CODE)
    with q.mysql.engine.begin() as conn:
        conn.execute(text('INSERT INTO stock(unified_code,name) VALUES (:code,:name)'),
                     [dict(code=CODE, name='原股票'), dict(code='002718.SZ', name='保留股票')])
    assert not await q.removed_from_pool(CODE)

    async def fetch(*args, **kwargs):
        with q.mysql.engine.begin() as conn:
            conn.execute(text('DELETE FROM stock WHERE unified_code=:code'), dict(code=CODE))
        raise EmptyHistoryResponse(1, 211 if financial else 210)

    async def metadata(*args, **kwargs):
        assert kwargs['params']['filter'] == f'(SECUCODE="{CODE}")'
        row = dict(SECUCODE=CODE, SECURITY_CODE=CODE[:6], LISTING_DATE='2020-01-01 00:00:00', LISTING_STATE='2')
        return httpx.Response(200, json=dict(success=True, result=dict(count=1, pages=1, data=[row])))

    monkeypatch.setattr(module, 'fetch_history', fetch)
    monkeypatch.setattr(c.http, 'request', metadata)
    result = await c._execute(fresh=True)
    assert result['phase'] == 'complete' and result['pages'] == 0
    assert result['exited_units'] == 1 and result['last_exited_security'] == CODE
    assert not await q.has_history(CODE, financial=financial)
    assert await store.client.xlen(store.stream) == 0
