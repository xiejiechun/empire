"""A changing catalogue must never reinterpret an unfinished batch's position."""
import base64
import copy
import json
import random
import zlib
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from empire.core.time import CHINA
from empire.features.yuanhang import collector as module
from empire.features.yuanhang.frozen_scope import decode_scope, encode_scope
from empire.plugins.infra.routing import USE_PROXY
from tests.test_yuanhang_checkpoint import harness

OLD = ['000002.SZ', '000004.SZ', '600001.SH']
CHANGED = [
    ['000001.SZ', *OLD],  # Insertion before the confirmed prefix.
    OLD[1:],  # Removal of an already processed security.
    [OLD[0], '000005.SZ', OLD[2]],  # Same count, different identities.
]


def packed(raw):
    return 'd1:' + base64.b85encode(zlib.compress(raw)).decode('ascii')


def test_codec_roundtrip_all_markets_and_full_range():
    codes = ['000000.BJ', '000000.SH', '000000.SZ', '999999.BJ', '999999.SH', '999999.SZ']
    assert decode_scope(encode_scope(codes), module.digest(codes)) == codes
    values = sorted(random.Random(20261118).sample(range(3000000), 5583))
    codes = [f'{v//3:06}.{("BJ", "SH", "SZ")[v%3]}' for v in values]
    proof = encode_scope(codes)
    assert len(json.dumps(dict(scope_codes=proof)).encode()) < 15000
    assert decode_scope(proof, module.digest(codes)) == codes


def test_incompressible_pool_fails_before_writing_instead_of_raising_public_limit():
    values = sorted(random.Random(20261118).sample(range(3000000), 15000))
    codes = [f'{v//3:06}.{("BJ", "SH", "SZ")[v%3]}' for v in values]
    with pytest.raises(ValueError, match='超过断点容量'):
        encode_scope(codes)


@pytest.mark.parametrize('codes', [[], ['bad'], OLD[::-1], [OLD[0], OLD[0]], [None], [[]], OLD * 5001])
def test_invalid_scope_cannot_be_saved(codes):
    with pytest.raises(ValueError):
        encode_scope(codes)


@pytest.mark.parametrize('proof', [None, '', 'd2:abc', 'd1:你', 'd1:~', 'd1:' + 'a'*14000,
    packed(b''), packed(b'a'), packed(b'\0\0\0'), packed((3000001).to_bytes(3, 'big')),
    packed(b'\0\0\1'*15001), packed(b'\0\0\1')[:-1],
    packed(b'\0\0\1') + '00000',
    'd1:' + base64.b85encode(zlib.compress(b'\0\0\1') * 2).decode('ascii')])
def test_corrupt_truncated_or_oversize_proof_is_rejected(proof):
    with pytest.raises(ValueError):
        decode_scope(proof, module.digest(['000000.BJ']))


def test_valid_proof_cannot_be_rebound_to_another_hash():
    with pytest.raises(ValueError, match='摘要不匹配'):
        decode_scope(encode_scope(OLD), module.digest(OLD[1:]))


@pytest.mark.parametrize('financial', [False, True])
@pytest.mark.parametrize('current', CHANGED)
async def test_changed_pool_resumes_original_suffix_then_next_round_uses_new_pool(monkeypatch, financial, current):
    c = harness(monkeypatch, OLD, financial=financial)
    c.ingest.fail_page = 2 if financial else 3
    token = USE_PROXY.set(True)
    try:
        with pytest.raises(ValueError, match='interrupted'):
            await c._execute()
        before = copy.deepcopy(c.ingest.state['cursor'])
        assert before['next_index'] == 1
        c.query.collection_scope.return_value = (current, before['through'])
        c.ingest.fail_page = None
        c.fetch.reset_mock()
        result = await c._execute(fresh=True)
        assert result['batch_id'] == before['batch_id'] and result['scope_hash'] == before['scope_hash']
        assert [call.args[0][0] for call in c.fetch.await_args_list] == OLD[1:]
        expected_pages = len(OLD) * (1 if financial else 2)
        assert result['pages'] == expected_pages == len(c.ingest.messages)
        assert {e.batch_id for e in c.ingest.messages} == {before['batch_id']}
        c.fetch.reset_mock()
        module.wait_for_archive = AsyncMock()
        next_round = await c._execute(fresh=True)
        assert next_round['batch_id'] != before['batch_id']
        assert decode_scope(c.ingest.state['cursor']['scope_codes'], next_round['scope_hash']) == current
        assert [call.args[0][0] for call in c.fetch.await_args_list] == current
    finally:
        USE_PROXY.reset(token)


async def test_changed_pool_preserves_partially_published_security_plan(monkeypatch):
    c = harness(monkeypatch, OLD)
    c.ingest.fail_page = 2
    token = USE_PROXY.set(True)
    try:
        with pytest.raises(ValueError, match='interrupted'):
            await c._execute(fresh=True)
        original = copy.deepcopy(c.ingest.state['cursor'])
        c.query.collection_scope.return_value = (CHANGED[1], '2026-10-26')
        c.ingest.fail_page = None
        result = await c._execute()
        assert result['batch_id'] == original['batch_id'] and result['through'] == original['through']
        assert [e.raw_payload['history']['code'] for e in c.ingest.messages] == [code for code in OLD for _ in range(2)]
        assert [e.raw_payload['history']['year'] for e in c.ingest.messages] == [2025, 2026]*3
    finally:
        USE_PROXY.reset(token)


@pytest.mark.parametrize('financial', [False, True])
async def test_changed_pool_awaiting_archive_finishes_original_batch_without_refetch(monkeypatch, financial):
    c = harness(monkeypatch, OLD, financial=financial)
    module.wait_for_archive.side_effect = ValueError('archive unavailable')
    token = USE_PROXY.set(True)
    try:
        with pytest.raises(ValueError, match='archive unavailable'):
            await c._execute()
        before = copy.deepcopy(c.ingest.state['cursor'])
        c.query.collection_scope.return_value = (CHANGED[0], before['through'])
        module.wait_for_archive.side_effect = None
        c.fetch.reset_mock()
        result = await c._execute()
        assert result['phase'] == 'complete' and result['batch_id'] == before['batch_id']
        assert result['pages'] == before['pages']
        c.fetch.assert_not_awaited()
    finally:
        USE_PROXY.reset(token)


async def test_legacy_mismatch_or_damaged_proof_preserves_entire_checkpoint(monkeypatch):
    c = harness(monkeypatch, OLD)
    token = USE_PROXY.set(True)
    try:
        c.ingest.fail_page = 2
        with pytest.raises(ValueError, match='interrupted'):
            await c._execute()
        for broken in (None, 'd1:broken'):
            cursor = c.ingest.state['cursor']
            if broken is None:
                cursor.pop('scope_codes')
            else:
                cursor['scope_codes'] = broken
            c.query.collection_scope.return_value = (CHANGED[0], cursor['through'])
            before = copy.deepcopy(c.ingest.state)
            c.fetch.reset_mock()
            with pytest.raises(ValueError):
                await c._execute(fresh=True)
            assert c.ingest.state == before
            c.fetch.assert_not_awaited()
    finally:
        USE_PROXY.reset(token)


async def test_matching_legacy_cursor_gains_proof_without_resetting_batch(monkeypatch):
    c = harness(monkeypatch, OLD, financial=True)
    token = USE_PROXY.set(True)
    try:
        c.ingest.fail_page = 2
        with pytest.raises(ValueError, match='interrupted'):
            await c._execute()
        cursor = c.ingest.state['cursor']
        cursor.pop('scope_codes')
        before = copy.deepcopy(cursor)
        c.ingest.fail_page = None
        c.fetch.reset_mock()
        result = await c._execute()
        assert result['batch_id'] == before['batch_id'] and result['pages'] == 3
        assert [call.args[0][0] for call in c.fetch.await_args_list] == OLD[1:]
        assert decode_scope(c.ingest.state['cursor']['scope_codes'], result['scope_hash']) == OLD
    finally:
        USE_PROXY.reset(token)


async def test_closed_source_gap_new_day_uses_latest_pool(monkeypatch):
    from empire.contracts.collector import CollectionSourceGap
    from tests.test_yuanhang_capital_gap import CODES, setup

    c, _ = setup(monkeypatch)
    token = USE_PROXY.set(True)
    try:
        with pytest.raises(CollectionSourceGap):
            await c._execute()
        old = copy.deepcopy(c.ingest.state['cursor'])
        c.ingest.state['cursor']['run_date'] = (datetime.now(CHINA).date() - timedelta(days=1)).isoformat()
        current = [*CODES, '000004.SZ']
        c.query.collection_scope.return_value = (current, old['through'])
        module.wait_for_archive = AsyncMock()
        c.fetch.reset_mock()
        with pytest.raises(CollectionSourceGap):
            await c._execute()
        after = c.ingest.state['cursor']
        assert after['batch_id'] != old['batch_id']
        assert decode_scope(after['scope_codes'], after['scope_hash']) == current
        assert [call.args[0][0] for call in c.fetch.await_args_list] == current
    finally:
        USE_PROXY.reset(token)


async def test_interrupted_gap_retry_crosses_date_without_losing_published_plan(monkeypatch):
    from empire.contracts.collector import CollectionSourceGap
    from tests.test_yuanhang_capital_gap import CODES, setup

    c, complete = setup(monkeypatch)
    token = USE_PROXY.set(True)
    try:
        with pytest.raises(CollectionSourceGap):
            await c._execute()
        advance = c.ingest.advance_checkpoint
        async def interrupt(**kwargs):
            if kwargs['cursor'].get('retry_deferred') and kwargs['cursor']['next_index'] == 2:
                raise ValueError('interrupted position')
            return await advance(**kwargs)
        c.ingest.advance_checkpoint = interrupt
        c.fetch.side_effect = None
        c.fetch.return_value = complete
        with pytest.raises(ValueError, match='interrupted position'):
            await c._execute()
        old = c.ingest.state['cursor']
        assert 'current_plan' in old and old['retry_deferred'] and old['pages'] == 3
        old['run_date'] = (datetime.now(CHINA).date() - timedelta(days=1)).isoformat()
        c.query.collection_scope.return_value = (CODES[1:], old['through'])
        c.ingest.advance_checkpoint = advance
        c.fetch.reset_mock()
        result = await c._execute()
        assert result['batch_id'] == old['batch_id'] and result['pages'] == len(c.ingest.messages) == 3
        assert [call.args[0][0] for call in c.fetch.await_args_list] == [CODES[1]]
    finally:
        USE_PROXY.reset(token)
