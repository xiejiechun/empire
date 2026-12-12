"""Spawned parsing preserves business data and retains result ownership."""
import asyncio
import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from empire.contracts.data import BackpressureError
from empire.core.time import CHINA
from empire.features.financial_statements.collector import ThsStatementCollector
from empire.features.financial_statements.contract import parse as parse_statement
from empire.features.holders.source import parse_all
from empire.features.industries.collector import ThsIndustryCollector
from empire.features.industries.source import BASE, members_url, parse_catalog, parse_members
from empire.features.ths_capital.source import parse
from empire.features.yuanhang_indices.member_collector import MemberCollector
from empire.features.yuanhang_indices.members_source import parse_members as parse_index_members
from empire.plugins.infra.resources import ByteBudget
from tests.catalog_factory import builtin_catalog
from tests.prefetch_source import prefetch_http
from tests.test_ths_capital import STOCK, source
from tests.test_ths_capital_lifecycle import configured
from tests.test_ths_holders import STOCK as HOLDER_STOCK
from tests.test_ths_holders import configured as configured_holders
from tests.test_ths_holders import source as holder_source
from tests.test_ths_industries import CATALOG, member_page
from tests.test_ths_statements import STOCK as STATEMENT_STOCK
from tests.test_ths_statements import large_source
from tests.test_yuanhang_indices import member_html


def complete_body():
    return source().replace('项目完整&lt;br&gt;简介', '完整详情' * 3000).encode('gb18030')


async def started_catalog(budget=None):
    catalog = builtin_catalog()
    budget = budget or ByteBudget(64 * 1024 * 1024)
    await catalog.start(SimpleNamespace(get=lambda name: SimpleNamespace(buffer_budget=budget)))
    return catalog, budget


async def test_theme_detail_offloads_large_complete_body_and_retains_unit_workspace():
    from empire.features.themes.detail_model import parse_detail
    from empire.features.themes.detail_source import fetch_detail
    from empire.plugins.collection.unit_prefetch import BorrowedReservation
    from tests.test_theme_detail_source import sample
    value = dict(sample(), NewsContent=None, Introduction='完整题材介绍' * 10000)
    body = json.dumps(value).encode()
    catalog, budget = await started_catalog()
    owner = budget.try_reserve(262144)
    response = httpx.Response(200, content=body)
    http = prefetch_http(buffer_budget=budget, request=AsyncMock(return_value=response))
    try:
        result = await fetch_detail(http, '148', project_id='test-theme', catalog=catalog,
            reservation=BorrowedReservation(owner))
        assert result == parse_detail(value, '148')
        assert catalog.compute_lane.health()['started'] and response.is_closed
        assert budget.used == owner.size and owner.size > len(body)
        http.request.assert_awaited_once()
    finally:
        owner.release()
        await catalog.stop()
    assert budget.used == 0


async def test_maximum_theme_association_set_keeps_event_loop_running():
    from tests.test_theme_detail_source import sample
    value=sample()
    template=value['Table'][0]['Level1']
    stock=template['Stocks'][0]
    stocks=[dict(stock,StockID=f'{i:06d}',prod_name=f'示例{i}') for i in range(1,10001)]
    value['Table']=[{'Level1':dict(template,ID=str(i),Stocks=stocks)} for i in range(1,6)]
    value['StockList']=[dict(StockID=row['StockID'],prod_name=row['prod_name'],
        Tag=[dict(ID=str(i),Name=template['Name'],Reason=stock['Reason']) for i in range(1,6)]) for row in stocks]
    value['Introduction']='x'*1048576
    value['NewsContent']=None
    body=json.dumps(value,ensure_ascii=False).encode()
    catalog,budget=await started_catalog(ByteBudget(128*1024*1024))
    ticks=0
    async def heartbeat():
        nonlocal ticks
        while True:
            ticks+=1
            await asyncio.sleep(0.01)
    pulse=asyncio.create_task(heartbeat())
    result=None
    try:
        result=await catalog.compute_source('kaipanla.theme_detail',body,'148',None)
        assert len(result.value['stocks'])==10000 and len(result.value['relations'])==50000
        assert catalog.compute_lane.health()['started'] and ticks>=3
        assert 0<budget.used<=budget.limit
        assert result.value['introduction']==value['Introduction']
        assert result.value['categories'][0]['category_id']=='1'
    finally:
        pulse.cancel()
        await asyncio.gather(pulse,return_exceptions=True)
        if result:
            result.close()
        await catalog.stop()
    assert budget.used==0


@pytest.mark.parametrize('offload',[False,True])
async def test_theme_invalid_structure_records_original_error_body_and_identity(offload):
    from empire.features.themes.detail_source import fetch_detail
    from tests.test_theme_detail_source import sample
    value = dict(sample(), Unexpected=None)
    if offload:
        value['Introduction']='完整题材说明'*10000
    response = httpx.Response(200, json=value)
    records = SimpleNamespace(add_error=AsyncMock())
    http = prefetch_http(request=AsyncMock(return_value=response))
    catalog,budget=await started_catalog() if offload else (None,None)
    try:
        with pytest.raises(ValueError, match='Unexpected') as error:
            await fetch_detail(http, '148', project_id='test-theme', records=records, stats={},catalog=catalog)
        if budget:
            assert budget.used==0 and catalog.compute_lane.pending==0
    finally:
        if catalog:
            await catalog.stop()
    assert error.value.diagnostic_recorded and response.is_closed
    fields = records.add_error.call_args.kwargs
    assert fields['metadata']['theme_id'] == '148'
    assert fields['metadata']['structure']['extra'] == ['Unexpected']
    assert fields['raw_body'] == response.content


async def test_holder_fetch_offloads_complete_page_and_keeps_ordered_ownership():
    collector = configured_holders()
    catalog, budget = await started_catalog()
    collector.catalog = catalog
    body = holder_source(tied=True).encode('gb18030') + b'<!--' + b' ' * 8192 + b'-->'
    collector.http.request.side_effect = None
    collector.http.request.return_value = httpx.Response(200, content=body)
    pending = await collector.fetch(HOLDER_STOCK, defer=True)
    try:
        reports, observed, _, gaps = await pending.consume()
        expected_gaps = []
        assert reports == parse_all(body, HOLDER_STOCK, observed.astimezone(CHINA).date(), gaps=expected_gaps)
        assert gaps == expected_gaps
        assert catalog.compute_lane.health()['started']
        assert 0 < budget.used <= budget.limit
    finally:
        pending.close()
        await catalog.stop()
    assert budget.used == 0
    assert collector.http.request.await_count == 1


@pytest.mark.parametrize('kind', ['income', 'balance', 'cashflow'])
async def test_statement_fetch_offloads_complete_matrix(kind):
    collector = ThsStatementCollector(kind)
    body = large_source(kind)
    response = httpx.Response(200, json=body)
    collector.http = prefetch_http(request=AsyncMock(return_value=response))
    collector.ingest = SimpleNamespace(ensure_capacity=AsyncMock())
    catalog, budget = await started_catalog()
    collector.catalog = catalog
    try:
        rows, observed, _ = await collector.fetch(STATEMENT_STOCK)
        assert rows == parse_statement(kind, body, STATEMENT_STOCK)
        assert isinstance(observed, datetime)
        assert catalog.compute_lane.health()['started']
        assert budget.used == 0 and collector.http.request.await_count == 1
    finally:
        await catalog.stop()


@pytest.mark.parametrize('kind', ['directory', 'industry_members', 'index_members'])
async def test_large_listing_fetch_offloads_html_without_changing_contents(kind):
    collector = MemberCollector() if kind == 'index_members' else ThsIndustryCollector()
    collector.session = SimpleNamespace(headers=lambda _: {})
    collector.ingest = SimpleNamespace(ensure_capacity=AsyncMock())
    if kind == 'index_members':
        html = member_html()
        expected = parse_index_members(html, '1A0001')
        args = ({'code': '1A0001'},)
        options = {'reservation': None}
    elif kind == 'industry_members':
        html = member_page()
        expected = parse_members(html, '881155')
        args = (members_url('881155'), 'ths.industry_members', '881155')
        options = {'defer': True}
    else:
        html = CATALOG
        expected = parse_catalog(html)
        args = (BASE, 'ths.industries')
        options = {'defer': True}
    response = httpx.Response(200, content=html.encode('gb18030') + b'<!--' + b' ' * 8192 + b'-->')
    collector.http = prefetch_http(request=AsyncMock(return_value=response))
    catalog, budget = await started_catalog()
    collector.catalog = catalog
    try:
        pending = await collector.fetch(*args, **options)
        try:
            assert await pending.consume() == expected
            assert catalog.compute_lane.health()['started']
            assert 0 < budget.used <= budget.limit
        finally:
            pending.close()
        assert response.is_closed and budget.used == 0
        assert collector.http.request.await_count == 1
    finally:
        await catalog.stop()


async def test_spawned_source_preserves_all_rows_details_dates_and_availability():
    catalog, budget = await started_catalog()
    body, today = complete_body(), date(2026, 11, 6)
    try:
        result = await catalog.compute_source('ths.capital', body, STOCK, today)
        assert result.value == parse(body, STOCK, today)
        assert result.value['rows']['capital_project'][0]['description'] == '完整详情' * 3000
        assert 0 < budget.used <= budget.peak <= budget.limit
        assert catalog.compute_lane.health()['started']
        result.close()
        result.close()
        assert result.value is None and budget.used == 0
    finally:
        await catalog.stop()


async def test_source_exception_and_exhaustion_release_only_owned_bytes():
    catalog, budget = await started_catalog()
    body, today = complete_body(), date(2026, 11, 6)
    held = budget.try_reserve(budget.limit)
    try:
        with pytest.raises(BackpressureError, match='共享缓冲'):
            await catalog.compute_source('ths.capital', body, STOCK, today)
        assert budget.used == held.size and not catalog.compute_lane.health()['started']
        held.release()
        with pytest.raises(ValueError):
            await catalog.compute_source('ths.capital', body, {**STOCK, 'code': '600001'}, today)
        assert budget.used == 0 and catalog.compute_lane.pending == 0
        with pytest.raises(ValueError, match='未知来源'):
            await catalog.compute_source('unknown', body, STOCK, today)
        assert budget.used == 0
    finally:
        held.release()
        await catalog.stop()


def capital_response(method, url, **kwargs):
    return httpx.Response(200, request=httpx.Request(method, url), content=complete_body())


async def test_deferred_source_keeps_budget_until_ordered_publication_finishes():
    collector = configured()
    catalog, budget = await started_catalog(collector.http.buffer_budget)
    collector.catalog = catalog
    collector.http.request.side_effect = capital_response
    original = collector.ingest.publish_page
    seen = []

    async def publish(*args, **kwargs):
        if args[0][0].business_key != 'manifest':
            seen.append(budget.used)
            assert budget.used > 100000
        return await original(*args, **kwargs)

    collector.ingest.publish_page = publish
    try:
        await collector.execute()
        assert seen and budget.used == 0 and catalog.compute_lane.pending == 0
    finally:
        await catalog.stop()


async def test_cancel_waiting_for_source_slot_reclaims_lease_without_publication():
    collector = configured()
    catalog, budget = await started_catalog(collector.http.buffer_budget)
    collector.catalog = catalog
    collector.http.request.side_effect = capital_response
    for _ in range(catalog.compute_lane.workers):
        await catalog.compute_lane.slots.acquire()
    task = asyncio.create_task(collector.execute())
    try:
        async with asyncio.timeout(5):
            while not catalog.compute_lane.pending:
                await asyncio.sleep(.001)
        assert budget.used > 100000
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not collector.ingest.events
        assert budget.used == 0 and catalog.compute_lane.pending == 0
    finally:
        for _ in range(catalog.compute_lane.workers):
            catalog.compute_lane.slots.release()
        await catalog.stop()
