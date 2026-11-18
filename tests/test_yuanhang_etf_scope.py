"""Catalogue revisions cannot reinterpret a running ETF daily round."""
import asyncio
import copy
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from empire.features.yuanhang_etf.contract import digest
from empire.features.yuanhang_etf.price_scope import freeze, replan_legacy, work_scope
from tests.test_yuanhang_etf import CATALOG, ROWS, configured

NEW = dict(code='510010.SH', native_market='USHJ', name='新增ETF')


async def stopped(scope='recent'):
    c = configured()
    c.fetch.side_effect = ValueError('transport fixture stop')
    with pytest.raises(ValueError, match='fixture stop'):
        await c._round(scope)
    c.fetch.side_effect = None
    return c


@pytest.mark.parametrize('changed', [CATALOG[:1], [CATALOG[0], NEW], sorted([*CATALOG, NEW], key=lambda r: r['code']),
                                   [dict(r, name='新名称') for r in CATALOG]])
@pytest.mark.parametrize('scope', ['recent', 'backfill'])
async def test_identity_pool_and_names_change_only_next_round(changed, scope):
    c = await stopped(scope)
    before = copy.deepcopy(c.ingest.state['cursor'])
    c.query.catalog.return_value = changed
    c.selected_codes = ['999999']
    c.query.catalog.reset_mock()
    result = await c._round(scope)
    c.query.catalog.assert_not_called()
    assert result['batch_id'] == before['batch_id']
    assert result['through'] == before['through']
    assert [e.raw_payload['code'] for e in c.ingest.events] == [r['code'] for r in CATALOG]
    assert work_scope(result)[0] == [r['code'] for r in CATALOG]
    c.selected_codes = None
    next_round = await c._round(scope)
    assert next_round['batch_id'] != before['batch_id']
    assert work_scope(next_round)[0] == [r['code'] for r in changed]
    assert 'scope_codes' not in c.result(next_round)


async def test_partial_year_resume_preserves_original_plan_and_published_year():
    c = configured()
    c.query.catalog.return_value = CATALOG[:1]
    c.query.scope.return_value = ('2026-11-13', ['2026-11-13'])
    c.query.plans.side_effect = lambda codes, through, trades, **kw: {
        code: dict(start='2025-01-01', through=through, full=True, history_start='2025-01-01') for code in codes}
    c.fetch.return_value = ([['2025-12-31', *ROWS[0][1:]], *ROWS], datetime.now(UTC))
    publish = c.ingest.publish_page
    async def interrupted(messages, **kwargs):
        if c.ingest.events:
            raise asyncio.CancelledError
        return await publish(messages, **kwargs)
    c.ingest.publish_page = interrupted
    with pytest.raises(asyncio.CancelledError):
        await c._round('backfill', force=True)
    old = copy.deepcopy(c.ingest.state['cursor'])
    assert old['next_year'] == 2026 and old['current_plan']['start'] == '2025-01-01'
    c.ingest.publish_page = publish
    c.query.catalog.side_effect = AssertionError('must use frozen identity')
    c.fetch.return_value = (ROWS, datetime.now(UTC))
    result = await c._round('recent')
    assert result['batch_id'] == old['batch_id']
    assert [e.raw_payload['start'] for e in c.ingest.events] == ['2025-01-01', '2026-01-01']
    assert c.fetch.call_args.args[0] == ['159653.SZ', 'USZJ']
    assert c.plans['159653.SZ']['start'] == '2026-01-01'


async def test_awaiting_archive_does_not_require_current_catalog_or_selection():
    c = await stopped()
    cursor = c.ingest.state['cursor']
    cursor.update(phase='awaiting_archive', next_index=len(CATALOG), pages=3)
    c.query.catalog.side_effect = AssertionError('catalog unavailable')
    c.query.plans.reset_mock()
    before_calls = c.fetch.call_count
    result = await c._round('backfill', force=True)
    assert result['phase'] == 'complete' and result['pages'] == 3
    assert c.fetch.call_count == before_calls and not c.query.plans.called
    assert c.confirmation.page_status.call_args.args[-2:] == (cursor['batch_id'], 3)


async def test_fresh_finishes_all_old_identities_before_new_full_round():
    c = await stopped()
    old_batch = c.ingest.state['cursor']['batch_id']
    c.query.catalog.return_value = [NEW]
    c.query.scope_names.return_value = {r['code']: r['name'] for r in [*CATALOG, NEW]}
    await c.execute(fresh=True)
    assert [e.raw_payload['code'] for e in c.ingest.events] == [*[r['code'] for r in CATALOG], NEW['code']]
    assert all(e.batch_id == old_batch for e in c.ingest.events[:2])
    assert c.ingest.events[-1].batch_id != old_batch


@pytest.mark.parametrize('broken', ['d1:?', 'd1:', None])
async def test_broken_proof_never_advances_or_fetches(broken):
    c = await stopped()
    c.ingest.state['cursor']['scope_codes'] = broken
    before = copy.deepcopy(c.ingest.state)
    c.fetch.reset_mock()
    with pytest.raises(ValueError):
        await c._round('recent', force=True)
    assert c.ingest.state == before and not c.fetch.called


async def test_legacy_matching_upgrades_but_mismatching_requires_explicit_maintenance():
    c = await stopped()
    c.ingest.state['cursor'].pop('scope_codes')
    c.ingest.state['cursor'].pop('scope_hash')
    legacy = copy.deepcopy(c.ingest.state['cursor'])
    c.query.catalog.return_value = [NEW]
    before = copy.deepcopy(c.ingest.state)
    with pytest.raises(ValueError, match='显式维护'):
        await c._round('recent', force=True)
    assert c.ingest.state == before
    c.query.catalog.return_value = CATALOG
    await c._round('recent')
    assert c.ingest.state['cursor']['batch_id'] == legacy['batch_id']
    assert work_scope(c.ingest.state['cursor'])[0] == [r['code'] for r in CATALOG]


def test_5000_maximum_scope_stays_within_shared_cursor_bound():
    catalog = [dict(code=f'{i:06}.SH', name='ETF', native_market='USHJ') for i in range(5000)]
    cursor = freeze(dict(scope='recent', force=False, work=None, next_index=4999,
        batch_id='a'*32, trades=['2026-11-13']*10, current_plan=dict(start='1900-01-01'),
        source_gap_examples=[r['code'] for r in catalog[:20]]), catalog)
    assert len(json.dumps(cursor, ensure_ascii=False).encode()) < 16384
    assert work_scope(cursor)[0] == [r['code'] for r in catalog]
    wrong = {**cursor, 'scope_hash': digest(['511980.SH'])}
    with pytest.raises(ValueError):
        work_scope(wrong)
    with pytest.raises(ValueError):
        freeze(cursor, [dict(code='000001.BJ', native_market='USHJ')])


async def test_legacy_maintenance_preserves_batch_pages_and_cutoff_replans_sql_only():
    c = await stopped()
    old = {k: v for k, v in c.ingest.state['cursor'].items() if k not in ('scope_codes', 'scope_hash')}
    old.update(next_index=1, pages=3, collected=15, source_gap_count=1)
    new = replan_legacy(old, CATALOG)
    for key in ('batch_id', 'pages', 'collected', 'through', 'trades', 'observed_at'):
        assert new[key] == old[key]
    assert new['next_index'] == new['source_gap_count'] == 0
    c.ingest.state['cursor'] = new
    original = c.query.plans.side_effect
    async def plans(codes, through, trades, **kwargs):
        result = await original(codes, through, trades, **kwargs)
        result[CATALOG[0]['code']]['start'] = None
        return result
    c.query.plans.side_effect = plans
    c.fetch.reset_mock()
    await c._round('recent')
    assert [call.args[0][0] for call in c.fetch.call_args_list] == [CATALOG[1]['code']]
    for patch in [dict(current_plan={'start': '2026-01-01'}), dict(next_year=2027), dict(force=True), dict(scope='backfill')]:
        with pytest.raises(ValueError):
            replan_legacy({**old, **patch}, CATALOG)


async def test_all_units_publish_before_confirmation_and_failure_retains_prefix():
    c = configured()
    async def confirm(*args):
        assert len(c.ingest.events) == 2
        raise asyncio.CancelledError
    c.confirmation.page_status = AsyncMock(side_effect=confirm)
    with pytest.raises(asyncio.CancelledError):
        await c._round('recent')
    assert c.ingest.state['cursor']['phase'] == 'awaiting_archive'
    assert len(c.ingest.events) == 2
