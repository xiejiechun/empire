"""ETF frozen scope across formal catalogue revisions, SQL and archive replay."""
import asyncio
import copy
import json
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from empire.features.yuanhang_etf.contract import CATALOG_DATASET
from empire.features.yuanhang_etf.price_scope import replan_legacy, work_scope
from scripts.maintain_yuanhang_etf_scope import maintain
from tests.integration import test_yuanhang_etf_archive as archive_tests
from tests.test_yuanhang_etf import CATALOG

etfs = archive_tests.etfs
envelope = archive_tests.envelope

pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.environ.get('EMPIRE_INTEGRATION') != '1', reason='Private SQL opt-in')]


@pytest.mark.parametrize('change', ['removed', 'added', 'renamed', 'replaced'])
async def test_frozen_catalogue_resumes_original_complete_set_and_clears(etfs, change):
    manager, catalog, prices, _, store, publish = etfs
    await catalog.execute(fresh=True)
    original_publish = prices.ingest.publish_page
    async def interrupted(messages, **kwargs):
        await original_publish(messages, **kwargs)
        raise asyncio.CancelledError
    prices.ingest.publish_page = interrupted
    with pytest.raises(asyncio.CancelledError):
        await prices._round('recent')
    prices.ingest.publish_page = original_publish
    before = copy.deepcopy((await prices.ingest.checkpoint(prices.job_key))['cursor'])
    assert before['pages'] == 1 and before['next_index'] == 0
    added = dict(code='510010.SH', name='新ETF', native_market='USHJ')
    changed = {'removed': CATALOG[:1], 'added': sorted([*CATALOG, added], key=lambda r: r['code']),
               'renamed': [dict(r, name='新'+r['name']) for r in CATALOG],
               'replaced': [CATALOG[0], added]}[change]
    await publish(envelope(CATALOG_DATASET, payload=dict(catalog=changed), observed=datetime.now(UTC)+timedelta(seconds=1)))
    prices.selected_codes = ['999999']
    prices.fetch.reset_mock()
    result = await asyncio.wait_for(prices._round('recent'), 20)
    assert result['batch_id'] == before['batch_id']
    assert work_scope(result)[0] == [r['code'] for r in CATALOG]
    assert [call.args[0][0] for call in prices.fetch.call_args_list] == [CATALOG[1]['code']]
    for row in CATALOG:
        actual = (await prices.query.browse(code=row['code']))['rows']
        assert len(actual) == 1 and str(actual[0]['close']) == '100.0450000000'
    assert await prices.query.scope_names([r['code'] for r in CATALOG]) == {
        r['code']: ('新'+r['name'] if change == 'renamed' else r['name']) for r in CATALOG}
    assert await store.client.xlen(store.stream) == 0
    assert manager.registry.get('archive.worker')


async def test_explicit_legacy_replan_preserves_batch_avoids_confirmed_download(etfs):
    _, catalog, prices, _, store, _ = etfs
    await catalog.execute(fresh=True)
    await prices._round('recent')
    old = (await prices.ingest.checkpoint(prices.job_key))['cursor']
    old = {k: v for k, v in old.items() if k not in ('scope_codes', 'scope_hash')}
    old.update(phase='collecting', next_index=1, next_year=1900, pool_hash='old catalogue content')
    state = await prices.ingest.checkpoint(prices.job_key)
    restored = replan_legacy(old, CATALOG)
    await prices.ingest.advance_checkpoint(job_key=prices.job_key, expected_revision=state['revision'], cursor=restored)
    prices.fetch = AsyncMock(side_effect=AssertionError('SQL already proves this range'))
    result = await asyncio.wait_for(prices._round('recent'), 20)
    assert result['batch_id'] == old['batch_id'] and result['pages'] == old['pages']
    prices.fetch.assert_not_called()
    assert await store.client.xlen(store.stream) == 0


@pytest.mark.parametrize('same_batch', [False, True])
async def test_maintenance_confirms_exact_batch_and_preserves_other_messages(etfs, tmp_path, same_batch):
    from empire.core.config import load_config
    manager, catalog, prices, _, store, _ = etfs
    await catalog.execute(fresh=True)
    await prices._round('recent')
    state = await prices.ingest.checkpoint(prices.job_key)
    old = {k: v for k, v in state['cursor'].items() if k not in ('scope_codes', 'scope_hash')}
    old.update(phase='collecting', next_index=1, next_year=1900)
    await prices.ingest.advance_checkpoint(job_key=prices.job_key, expected_revision=state['revision'], cursor=old)
    args = SimpleNamespace(apply=True, backup=str(tmp_path/'backup.json'))
    cfg = load_config()
    cfg['redis']['namespace'] = store.prefix
    async with manager.registry.get('archive.worker').lock:
        ident = await store.client.xadd(store.stream, {'envelope': json.dumps({
            'source': prices.source, 'job_key': prices.job_key,
            'batch_id': old['batch_id'] if same_batch else 'other-batch'})})
        if same_batch:
            with pytest.raises(ValueError, match='not confirmed archived'):
                await maintain(cfg, args)
            assert (await prices.ingest.checkpoint(prices.job_key))['cursor'] == old
            assert not (tmp_path/'backup.json').exists()
        else:
            report = await maintain(cfg, args)
            assert report['pending_batch'] == 0 and report['shared_pending'] == 1
            assert report['batch_id'] == old['batch_id'] and report['pages'] == old['pages']
            assert json.loads((tmp_path/'backup.json').read_text('utf-8'))['state']['cursor']
        assert (await store.client.xrange(store.stream))[0][0] == ident
