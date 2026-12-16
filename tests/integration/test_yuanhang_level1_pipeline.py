import asyncio
import os
import struct
from datetime import date, datetime, time

import pytest
from sqlalchemy import text

from empire.bootstrap import build_manager
from empire.contracts.collector import CollectionSourceGap
from empire.core.config import load_config
from empire.core.time import CHINA
from empire.features.yuanhang_level1.codec import encode
from empire.features.yuanhang_level1.tasks import unpack_days
from empire.sources.yuanhang_level1 import QUOTE
from empire.sources.yuanhang_wire import EmptyHistoryResponse
from tests.test_yuanhang_level1 import packet

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get('EMPIRE_INTEGRATION') != '1', reason='isolated MySQL required')]


def response(day, price, *, size=1, tagged=True, first=time(9, 15), first_volume=100):
    fields = [1, *[20 if k == 24 else 21 if k == 30 else k for k in QUOTE], 49]
    columns = b''.join(struct.pack('<IBBH', field, 4 if field == 1 else 2, 0, 4) for field in fields)
    extra = struct.pack('<IBBH16s', 5, 1, 0, 16, b'USHA600000')
    stamps = [2**31 + int(day.strftime('%Y%m%d'))] if tagged else []
    stamps.extend(int(datetime.combine(day, clock, CHINA).timestamp())
                  for clock in (first, time(10), time(14, 58), time(15)))
    body = b''.join(struct.pack('<25I', stamp, 10, 100, 1000, price, size, *range(2, 20), first_volume)
                    for stamp in stamps)
    table = b'hx1.0\0' + struct.pack('<iIHHI', len(stamps), 22 + len(columns), 100, 25, len(extra))
    table += columns + body + extra
    return struct.pack('<HiIHiBI', 17, 1, 205, 1, len(table)+4, 1, len(table)) + table


async def test_opening_gap_is_replanned_and_cannot_replace_complete_book(monkeypatch):
    manager = build_manager(load_config())
    day = date(2025, 12, 11)
    code = '600000.SH'
    first = time(9, 31, 31)
    first_volume = 80
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [day]
        daily.selected_codes = [code]
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                         dict(code=code, day=day))

        async def fetch(query, operation, args, lease):
            return operation(response(day, 9, first=first, first_volume=first_volume), *args)

        monkeypatch.setattr(daily, 'fetch', fetch)
        with pytest.raises(CollectionSourceGap, match='600000.SH 2025-12-11'):
            await daily.execute()
        before = await daily.ingest.checkpoint(daily.job_key)
        assert before['cursor']['last'] == '' and before['cursor']['pages'] == 0
        assert await daily.query.replay(code, day) is None
        error = (await daily.records.list_error_summaries(daily.project_id))['rows'][0]
        assert error['stage'] == 'history_opening' and '累计量' in error['error']
        first_volume = 100
        first = time(9, 29)
        with pytest.raises(ValueError, match='600000.SH 2025-12-11.*上午连续竞价'):
            await daily.execute()
        assert await daily.checkpoint_revision() == before['revision']
        for first, expected in [(time(9, 31, 31), 0), (time(9, 30, 3), 0), (time(9, 15), 1), (time(9, 30), 1)]:
            await daily.execute(baseline_revision=await daily.checkpoint_revision())
            row = (await daily.query.browse(code=code))['rows'][0]
            assert row['opening_count'] == expected
            assert bool(await daily.query.units(day, False, None)) == (expected == 0)
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_invalid_depth_recovery_checks_every_frame_before_publish(monkeypatch):
    manager = build_manager(load_config())
    day = date(2026, 12, 11)
    code = '600000.SH'
    calls = []
    latest = date(2026, 12, 14)
    replacement = response(day, 8, tagged=False)
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [day]
        daily.selected_codes = [code]

        async def units(*args):
            return [(code, 'USHA', day, (10, 100, 1000))]

        async def calendar(operation):
            return latest

        async def fetch(query, operation, args, lease):
            current = b'&end=0&' in query
            calls.append(current)
            # Raw HX field 25 from a damaged dated reply encodes 0.000115 shares.
            body = replacement if current else response(day, 9, size=0xe0000073)
            return await daily.catalog.compute_lane.call(operation, body, *args)

        monkeypatch.setattr(daily.query, 'units', units)
        monkeypatch.setattr(daily, 'fetch', fetch)
        original = daily.query.read
        monkeypatch.setattr(daily.query, 'read', calendar)
        with pytest.raises(CollectionSourceGap, match='600000.SH'):
            await daily.execute()
        assert calls == [False]
        revision = await daily.checkpoint_revision()
        gap = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert gap['phase'] == 'source_gap' and gap['last'] == '' and gap['pages'] == 0
        errors = await daily.records.list_error_summaries(daily.project_id)
        assert '字段 25' in errors['rows'][0]['error']
        latest = day
        with pytest.raises(ValueError, match='逐帧'):
            await daily.execute()
        assert await daily.checkpoint_revision() == revision
        replacement = response(day, 9, size=22200, tagged=False)
        result = await daily.execute()
        assert result['collected'] == 1
        assert calls == [False, False, True, False, True]
        monkeypatch.setattr(daily.query, 'read', original)
        frames = await daily.query.replay(code, day)
        assert len(frames) == 4 and frames[0][25] == 22200
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


@pytest.mark.parametrize('gap', ['depth', 'opening', 'empty', 'outage', 'initial_outage'])
async def test_historical_gap_keeps_coverage_pinned_across_resume(monkeypatch, gap):
    manager = build_manager(load_config())
    day = date(2026, 11, 24)
    count = {'outage': 7, 'initial_outage': 3}.get(gap, 4)
    codes = [f'60000{i}.SH' for i in range(count)]
    requests = []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.request_retries = 0
        daily.selected_days = [day]
        daily.selected_codes = codes
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO trade_calendar (trade_date,is_trade,updated_at) VALUES (:d,1,NOW())'),
                         dict(d=date(2026, 11, 25)))
            conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                         [dict(code=code, day=day) for code in codes])

        async def fetch(query, operation, args, lease):
            code = args[0]
            requests.append(code)
            if gap == 'initial_outage' or (gap == 'outage' and code != codes[0]):
                raise EmptyHistoryResponse(1, 205)
            if code == codes[3] and requests.count(code) == 1:
                raise ValueError('模拟中断')
            if gap == 'empty' and (code == codes[1] or (code == codes[0] and requests.count(code) == 1)):
                raise EmptyHistoryResponse(1, 205)
            size = 0x08000001 if gap == 'depth' and code == codes[1] else 100
            opening = dict(first=time(9, 31), first_volume=80) if gap == 'opening' and code == codes[1] else {}
            body = response(day, 9, size=size, **opening).replace(b'USHA600000', b'USHA' + code[:6].encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        monkeypatch.setattr(daily, 'fetch', fetch)
        if gap in ('outage', 'initial_outage'):
            valid = int(gap == 'outage')
            with pytest.raises(ValueError, match=f'连续{len(codes) - valid}个证券日'):
                await daily.execute()
            cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
            assert cursor.get('pages', 0) == valid
            assert cursor.get('last', '') == (codes[0] if valid else '')
            assert sorted(requests) == sorted(codes + codes[valid:])
            return
        with pytest.raises(ValueError, match='模拟中断'):
            await daily.execute()
        cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert cursor['pages'] == 2 and cursor['last'] == codes[0]
        assert cursor['scan']['last'] == codes[2] and cursor['gap_count'] == 1
        with pytest.raises(CollectionSourceGap, match='600001.SH'):
            await daily.execute(baseline_revision=await daily.checkpoint_revision())
        expected = codes + [codes[3]]
        if gap == 'empty':
            expected += codes[:2]
        assert sorted(requests) == sorted(expected)
        assert daily.stats['completed_units'] == 0 and daily.stats['source_gap_units'] == 1
        assert daily.stats['scanned_days'] == 1
        assert await daily.query.replay(codes[1], day) is None
        assert [unit[0] for unit in await daily.query.units(day, False, None)] == [codes[1]]
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


@pytest.mark.parametrize('valid,limit,rounds', [(0, 3, 2), (1, 6, 2), (1, 6, 6)])
async def test_outage_retries_only_blocked_group_before_resuming(monkeypatch, valid, limit, rounds):
    manager = build_manager(load_config())
    day = date(2024, 5, 30)
    codes = [f'60000{i}.SH' for i in range(valid + limit + 1)]
    group = codes[valid:-1]
    waits, requests = [], []
    expected = [60, 120] if rounds == 2 else [60, 120, 240] + [80] * 6 + [160] * 6 + [300]
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [day]
        daily.request_retries = rounds
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                         [dict(code=code, day=day) for code in codes])

        async def fetch(query, operation, args, lease):
            code = args[0]
            requests.append((len(waits), code))
            if code in group and len(waits) < len(expected):
                raise EmptyHistoryResponse(1, 205)
            body = response(day, 9).replace(b'USHA600000', b'USHA' + code[:6].encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        async def wait(seconds):
            cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
            assert cursor.get('pages', 0) == valid
            assert daily.http.buffer_budget.used == 0
            assert daily.stats['download_pending_pages'] == 0
            assert '回放为空' in daily.stats['current_unit']
            waits.append(seconds)

        monkeypatch.setattr(daily, 'fetch', fetch)
        monkeypatch.setattr('empire.features.yuanhang_level1.tasks.sleep', wait)
        result = await daily.execute()
        assert waits == expected
        assert sorted(code for attempt, code in requests if attempt == 1) == sorted(group * 2)
        if rounds == 6:
            staggered = [code for attempt, code in requests if 4 <= attempt < len(expected)]
            assert staggered == [code for code in group * 2 for _ in range(2)]
        assert sorted(code for attempt, code in requests if attempt == len(expected)) == codes[valid:]
        assert result['pages'] == len(codes) and result['phase'] == 'complete'
        assert daily.stats['source_gap_units'] == 0
        assert (await daily.records.list_error_summaries(daily.project_id))['total'] == 0
        for code in codes:
            assert len(await daily.query.replay(code, day)) == 4
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_bse_empty_group_keeps_gaps_but_allows_later_stocks_and_dates(monkeypatch):
    manager = build_manager(load_config())
    day = date(2024, 5, 30)
    older = date(2024, 5, 29)
    mainland = '689009.SH'
    blocked = [f'92000{i}.BJ' for i in range(6)]
    tail = '920017.BJ'
    calls = []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [date(2024, 6, 3), date(2024, 5, 31), day, older]
        daily.request_retries = 0
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                         [dict(code=mainland, day=d) for d in daily.selected_days] +
                         [dict(code=code, day=day) for code in [*blocked, tail]])

        async def fetch(query, operation, args, lease):
            code, market, session, _ = args
            calls.append((session, code))
            if code in blocked and stage < 3:
                raise EmptyHistoryResponse(1, 205)
            if code == tail and stage == 0:
                raise ValueError('北交所尾段中断')
            body = response(session, 9).replace(b'USHA600000', (market + code[:6]).encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        monkeypatch.setattr(daily, 'fetch', fetch)
        stage = 0
        with pytest.raises(ValueError, match='北交所尾段中断'):
            await daily.execute()
        before = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert before['last'] == mainland and before['pages'] == 3
        stage = 1
        calls.clear()
        with pytest.raises(CollectionSourceGap):
            await daily.execute()
        assert sorted(calls) == sorted([(day, c) for c in blocked * 2 + [tail]] + [(older, mainland)])
        gap = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert gap['last'] == mainland and gap['index'] == 2 and gap['gap_count'] == 6
        assert gap['gap_days'] == 1 and gap['pages'] == 5 and gap['batch_id'] == before['batch_id']
        assert daily.stats['completed_units'] == 3
        assert len(await daily.query.replay(tail, day)) == len(await daily.query.replay(mainland, older)) == 4
        assert [u[0] for u in await daily.query.units(day, False, None)] == blocked
        stage = 2
        calls.clear()
        # No mainland rows in this day's difference plan. Only the archive
        # proves other exchanges are covered, even after the batch has ended.
        with pytest.raises(CollectionSourceGap):
            await daily.execute()
        assert sorted(c for d, c in calls if d == day) == sorted(blocked * 2)
        stage = 3
        calls.clear()
        result = await daily.execute()
        assert result['phase'] == 'complete'
        assert sorted(c for d, c in calls if d == day) == blocked
        assert await daily.query.units(day, False, None) == []
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_new_trading_day_precedes_stalled_history_and_survives_restart(monkeypatch):
    manager = build_manager(load_config())
    history = date(2024, 5, 30)
    original = [date(2024, 6, 3), date(2024, 5, 31), history]
    added = date(2024, 6, 4)
    codes = [f'60000{i}.SH' for i in range(4)]
    calls = []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.request_retries = 0
        calendar = text('INSERT INTO trade_calendar (trade_date,is_trade,updated_at) VALUES (:day,1,NOW())')
        prices = text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)')
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(calendar, [dict(day=d) for d in original])
            conn.execute(prices, [dict(code=code, day=d) for d in original for code in codes])

        async def fetch(query, operation, args, lease):
            code, _, day, _ = args
            calls.append((day, code))
            if day == history and code == codes[1]:
                raise EmptyHistoryResponse(1, 205)
            if day == history and code == codes[-1] and stage < 3:
                raise ValueError('旧日中断')
            if day == added and code == codes[1] and stage == 1:
                raise ValueError('新增日中断')
            body = response(day, 9).replace(b'USHA600000', b'USHA' + code[:6].encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        monkeypatch.setattr(daily, 'fetch', fetch)
        stage = 0
        with pytest.raises(ValueError, match='旧日中断'):
            await daily.execute()
        before = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert before['scan'] == dict(index=2, last=codes[2])
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(calendar, [dict(day=added), dict(day=date(2024, 6, 5))])
            conn.execute(prices, [dict(code=code, day=added) for code in codes])
        stage = 1
        calls.clear()
        with pytest.raises(ValueError, match='新增日中断'):
            await daily.execute()
        assert {d for d, _ in calls} == {added}
        middle = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert middle['pages'] == before['pages'] + 1
        stage = 2
        calls.clear()
        with pytest.raises(ValueError, match='旧日中断'):
            await daily.execute()
        assert sorted(code for d, code in calls if d == added) == codes[1:]
        assert sorted(code for d, code in calls if d == history) == [codes[1], codes[1], codes[-1]]
        resumed = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert resumed['batch_id'] == before['batch_id']
        assert resumed['pages'] == before['pages'] + len(codes)
        assert unpack_days(resumed['calendar'])[resumed['scan']['index']] == history
        assert resumed['scan']['last'] == codes[2] and resumed['last'] == codes[0]
        assert resumed['gap_count'] == resumed['gap_days'] == 1
        assert daily.stats['completed_units'] == 3 and daily.stats['total_units'] == 4
        stage = 3
        calls.clear()
        with pytest.raises(CollectionSourceGap):
            await daily.execute()
        assert calls == [(history, codes[-1])]
        for code in codes:
            assert len(await daily.query.replay(code, added)) == 4
        assert await daily.query.replay(codes[1], history) is None
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_new_daily_prices_interrupt_replay_wait_and_resume_same_batch(monkeypatch):
    manager = build_manager(load_config())
    history, added = date(2024, 12, 31), date(2025, 1, 2)
    codes = [f'6000{i:02}.SH' for i in range(26)]
    calls, waits = [], []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.request_retries = 1

        def prepare(day, stocks):
            with daily.query.mysql.engine.begin() as conn:
                conn.execute(text('INSERT INTO trade_calendar (trade_date,is_trade,updated_at) VALUES (:day,1,NOW())'),
                             dict(day=day))
                conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                             [dict(code=code, day=day) for code in stocks])

        prepare(history, codes)

        async def fetch(query, operation, args, lease):
            code, _, day, _ = args
            calls.append((day, code))
            if day == history and code != codes[0] and not waits:
                raise EmptyHistoryResponse(1, 205)
            body = response(day, 9).replace(b'USHA600000', b'USHA' + code[:6].encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        async def wait(seconds):
            assert not waits and seconds == 60
            assert daily.stats['status'] == 'waiting_replay'
            assert daily.http.buffer_budget.used == 0
            checkpoint = (await daily.ingest.checkpoint(daily.job_key))['cursor']
            assert checkpoint['last'] == codes[0] and checkpoint['pages'] == 1
            waits.append(checkpoint['batch_id'])
            prepare(added, codes[:1])
            calls.clear()

        monkeypatch.setattr(daily, 'fetch', fetch)
        monkeypatch.setattr('empire.features.yuanhang_level1.tasks.sleep', wait)
        result = await daily.execute()
        assert [result['batch_id']] == waits
        assert calls[0] == (added, codes[0])
        assert sorted(calls[1:]) == [(history, code) for code in codes[1:]]
        assert result['pages'] == daily.stats['queued_records'] == len(codes) + 1
        assert daily.stats['completed_units'] == daily.stats['total_units'] == 2
        assert len(await daily.query.replay(codes[0], added)) == 4
        assert await daily.query.units(history, False, None) == []
        assert await manager.registry.get('redis.store').client.xlen(manager.registry.get('redis.store').stream) == 0
    finally:
        await manager.shutdown()


async def test_shenzhen_empty_cluster_recovers_missing_prefix_on_resume(monkeypatch):
    manager = build_manager(load_config())
    day = date(2024, 9, 27)
    codes = ['002414.SZ', '002415.SZ', '002416.SZ', '002418.SZ', '002419.SZ', '002420.SZ']
    calls = []
    resumed = False
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [date(2024, 10, 8), date(2024, 9, 30), day]
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                         [dict(code=code, day=d) for d in daily.selected_days for code in codes])

        async def fetch(query, operation, args, lease):
            code, _, session, _ = args
            if session == day:
                calls.append(code)
                if not resumed and code in codes[1:4]:
                    raise EmptyHistoryResponse(1, 205)
                if not resumed and code == codes[-1]:
                    raise ValueError('模拟中断')
            body = response(session, 9).replace(b'USHA600000', b'USZA' + code[:6].encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        monkeypatch.setattr(daily, 'fetch', fetch)
        with pytest.raises(ValueError, match='模拟中断'):
            await daily.execute()
        cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert cursor['scan']['last'] == codes[4] and cursor['gap_count'] == 3
        assert sorted(calls) == sorted(codes + codes[1:4])
        calls.clear()
        resumed = True
        with pytest.raises(CollectionSourceGap):
            await daily.execute(baseline_revision=await daily.checkpoint_revision())
        assert sorted(calls) == codes[1:4] + [codes[-1]]
        for code in codes:
            assert len(await daily.query.replay(code, day)) == 4
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_bse_dated_alias_resume_and_empty_fallback(monkeypatch):
    manager = build_manager(load_config())
    day = date(2025, 9, 30)
    codes = ['920001.BJ', '920002.BJ', '920047.BJ']
    calls = []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [date(2025, 10, 10), date(2025, 10, 9), day]
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                         [dict(code=code, day=d) for d in daily.selected_days for code in codes])

        async def fetch(query, operation, args, lease):
            symbol, _, session, _ = args
            assert b'code=' + symbol[:6].encode() + b'&' in query
            if session == day:
                calls.append(symbol)
                if symbol == '430047.BJ' or (symbol == codes[0] and len(calls) <= 4):
                    raise EmptyHistoryResponse(1, 205)
                if symbol == codes[2] and '430047.BJ' not in calls:
                    raise ValueError('模拟换码前中断')
            else:
                assert symbol in codes
            body = response(session, 9).replace(b'USHA600000', b'USTM' + symbol[:6].encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        monkeypatch.setattr(daily, 'fetch', fetch)
        with pytest.raises(ValueError, match='模拟换码前中断'):
            await daily.execute()
        cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert cursor['scan']['last'] == codes[1] and cursor['gap_count'] == 1
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO security_code_alias (legacy_code,unified_code,name,listing_date,'
                              "version_observed_at) VALUES (:old,:code,:code,'2022-01-01',NOW())"),
                         [dict(old='873001', code=codes[0]), dict(old='430047', code=codes[2])])
        calls.clear()
        with pytest.raises(CollectionSourceGap):
            await daily.execute(baseline_revision=await daily.checkpoint_revision())
        assert sorted(calls) == ['430047.BJ', '873001.BJ', '920047.BJ']
        for code in codes:
            assert len(await daily.query.replay(code, day)) == 4
        assert await daily.query.replay('873001.BJ', day) is None
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_beijing_after_close_recheck_and_unresolved_gap(monkeypatch):
    manager = build_manager(load_config())
    day = date(2026, 6, 8)
    codes = ['920100.BJ', '920175.BJ', '920176.BJ', '920177.BJ']
    calls = []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [day]
        daily.selected_codes = codes

        async def units(*args):
            return [(code, 'USTM', day, (10, 200, 2000)) for code in codes]

        async def fetch(query, operation, args, lease):
            code = args[0]
            calls.append(code)
            assert b'id=205&' in query and b'&date=20260608&' in query and b'&end=0&' not in query
            row = dict.fromkeys(QUOTE, 1) | {10: 10, 13: 100, 19: 1000}
            clocks = [time(9, 15), time(10), time(14, 58), time(15, 0, 1)]
            if code == codes[3] or (code == codes[0] and calls.count(code) == 2):
                clocks.append(time(15, 30, 1))
            rows = [row | {1: int(datetime.combine(day, clock, CHINA).timestamp())} for clock in clocks]
            if len(clocks) == 5:
                rows[-1].update({13: 200, 19: 2000})
            if code == codes[2]:
                rows[-1][10] = 11
            body = packet(205, rows).replace(b'USHA600000', b'USTM' + code[:6].encode())
            return await daily.catalog.compute_lane.call(operation, body, *args)

        monkeypatch.setattr(daily.query, 'units', units)
        monkeypatch.setattr(daily, 'fetch', fetch)
        with pytest.raises(CollectionSourceGap, match='920175.BJ'):
            await daily.execute()
        assert [calls.count(code) for code in codes] == [2, 2, 1, 1]
        cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert cursor['gap_count'] == 2 and cursor['last'] == codes[0] and cursor['pages'] == 2
        for code in codes[1:3]:
            assert await daily.query.replay(code, day) is None
        for code in (codes[0], codes[3]):
            frames = await daily.query.replay(code, day)
            assert len(frames) == 5 and frames[-2][13] == 100 and frames[-1][13] == 200
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_level1_round_trip(monkeypatch):
    manager = build_manager(load_config())
    day = date(2025, 12, 11)
    code = '600000.SH'
    price = 9
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        redis = manager.registry.get('redis.store')
        daily.selected_days = [day]
        daily.selected_codes = [code]

        async def units(*args):
            return [(code, 'USHA', day, (10, 100, 1000))]

        async def fetch(query, operation, args, lease):
            assert b'tracedetail=1' in query and operation is encode
            return await daily.catalog.compute_lane.call(operation, response(day, price), *args)

        monkeypatch.setattr(daily.query, 'units', units)
        monkeypatch.setattr(daily, 'fetch', fetch)
        versions = []
        for price in (9, 9, 8):
            result = await daily.execute(baseline_revision=await daily.checkpoint_revision())
            assert result['collected'] == 1
            assert await redis.client.xlen(redis.stream) == 0
            summary = (await daily.query.browse(code=code))['rows'][0]
            assert summary['frame_count'] == 4
            versions.append(summary['version_observed_at'])
            frames = await daily.query.replay(code, day)
            assert len(frames) == 4 and frames[0][24] == price
            first = await daily.query.ticks(code, day.isoformat(), limit=2)
            tail = await daily.query.ticks(code, day.isoformat(), after=first['next'], limit=2)
            assert first['rows'][0]['clock'] == '09:15:00' and first['rows'][0]['bids1'] == price
            assert tail['next'] is None and tail['rows'][-1]['clock'] == '15:00:00'
        assert versions[0] == versions[1] < versions[2]
        assert await daily.query.read(lambda c: c.execute(text('SELECT COUNT(*) FROM yuanhang_level1_day')).scalar()) == 1
    finally:
        await manager.shutdown()


async def test_daily_empty_result_refills_across_dates_without_publishing_early(monkeypatch):
    manager = build_manager(load_config())
    days = [date(2025, 1, 2), date(2024, 12, 31)]
    codes = ['600000.SH', '600001.SH', '600002.SH']
    next_day = asyncio.Event()
    requests = []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text('INSERT INTO trade_calendar (trade_date,is_trade,updated_at) VALUES (:day,1,NOW())'),
                         [dict(day=day) for day in days])
            conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,10,10,10,10,100,1000)'),
                         [dict(code=code, day=day) for code in codes for day in days])

        async def width(*args):
            return 2

        async def fetch(query, operation, args, lease):
            code, _, day, _ = args
            requests.append((day, code))
            if day == days[0] and code == codes[0]:
                await asyncio.wait_for(next_day.wait(), 10)
                assert await daily.checkpoint_revision() == 0
            if day == days[0] and code == codes[1]:
                raise EmptyHistoryResponse(1, 205)
            if day == days[1]:
                next_day.set()
            body = response(day, 9).replace(b'USHA600000', b'USHA' + code[:6].encode())
            return operation(body, *args)

        monkeypatch.setattr(daily.http, 'parallelism', width)
        monkeypatch.setattr(daily, 'fetch', fetch)
        clock = 100
        monkeypatch.setattr('empire.features.yuanhang_level1.tasks.monotonic', lambda: clock)
        with pytest.raises(CollectionSourceGap, match='600001.SH 2025-01-02'):
            await daily.execute()
        expected = [(day, code) for day in days for code in codes]
        assert sorted(requests) == sorted(expected + [(days[0], codes[1])])
        assert daily.stats['completed_units'] == 1 and daily.stats['scanned_days'] == 2
        assert daily.stats['scan_processed'] == daily.stats['scan_total'] == 3
        assert daily.stats['coverage_day'] == str(days[1])
        assert daily.stats['archived_count'] == daily.stats['expected_count'] == 3
        assert daily.stats['queued_records'] == 5 and daily.http.buffer_budget.used == 0
        assert daily.health()['queued_last_10s'] == 5
        clock += 10
        assert daily.health()['queued_last_10s'] == 0
        cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert cursor['index'] == 0 and cursor['last'] == codes[0] and cursor['scan']['index'] == 2
        for day, code in expected:
            frames = await daily.query.replay(code, day)
            assert bool(frames) == ((day, code) != (days[0], codes[1]))
        assert await manager.registry.get('redis.store').client.xlen(manager.registry.get('redis.store').stream) == 0
    finally:
        await manager.shutdown()


async def test_daily_parallel_failure_and_resumption_count_only_published_units(monkeypatch):

    manager = build_manager(load_config())
    day = date(2025, 12, 11)
    codes = ['600000.SH', '600001.SH', '600002.SH', '600003.SH']
    finished_later = asyncio.Event()
    requests = []
    try:
        await manager.start('collector.yuanhang_level1_daily')
        daily = manager.registry.get('collector.yuanhang_level1_daily')
        daily.selected_days = [day]
        daily.selected_codes = codes

        async def units(*args):
            return [(code, 'USHA', day, (10, 100, 1000)) for code in codes]

        async def width(*args):
            return 2

        async def fetch(query, operation, args, lease):
            code = args[0]
            requests.append(code)
            if code == codes[1] and requests.count(code) == 1:
                await asyncio.wait_for(finished_later.wait(), 10)
                raise ValueError('无效响应')
            body = response(day, 9).replace(b'USHA600000', b'USHA' + code[:6].encode())
            block = await daily.catalog.compute_lane.call(operation, body, *args)
            if code == codes[-1] and requests.count(code) == 1:
                finished_later.set()
            return block

        monkeypatch.setattr(daily.query, 'units', units)
        monkeypatch.setattr(daily.http, 'parallelism', width)
        monkeypatch.setattr(daily, 'fetch', fetch)
        with pytest.raises(ValueError, match='无效响应'):
            await daily.execute()
        assert daily.stats['queued_records'] == 1
        assert daily.stats['current_unit'] == f'{day} · {codes[1]}'
        cursor = (await daily.ingest.checkpoint(daily.job_key))['cursor']
        assert cursor['pages'] == 1 and cursor['last'] == codes[0]
        assert requests == codes
        result = await daily.execute(baseline_revision=await daily.checkpoint_revision())
        assert result['collected'] == 4 and daily.stats['queued_records'] == 3
        assert requests == codes + codes[1:]
        for code in codes:
            assert len(await daily.query.replay(code, day)) == 4
        redis = manager.registry.get('redis.store')
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()


async def test_live_auction_only_replaces_complete_redis_snapshot(monkeypatch):
    class AuctionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 3, 6, 9, 20, tzinfo=CHINA).astimezone(tz)

    manager = build_manager(load_config())
    try:
        await manager.start('collector.yuanhang_level1_live')
        live = manager.registry.get('collector.yuanhang_level1_live')
        redis = manager.registry.get('redis.store')
        monkeypatch.setattr('empire.features.yuanhang_level1.tasks.datetime', AuctionClock)
        original_read = live.query.read
        pool = [('600000.SH', 'USHA')]
        results = iter([1, pool, 1, pool, 1, pool, 1, pool])

        async def read(operation):
            return next(results)

        async def fetch(query, operation, args, lease):
            assert b'id=200&' in query
            row = dict.fromkeys(QUOTE, 0) | {5: 'USHA600000', 6: 9, 10: 10, 13: 100, 68763: 1200}
            return await live.catalog.compute_lane.call(operation, packet(200, [row]), *args)

        monkeypatch.setattr(live.query, 'read', read)
        monkeypatch.setattr(live, 'fetch', fetch)
        result = await live.execute()
        assert result['storage'] == 'redis_only'
        saved = await live.latest.browse()
        assert saved['rows'][0]['open_volume'] == '1200'
        assert 0 < await redis.client.ttl(live.latest.key) <= 86400
        pool.append(('600519.SH', 'USHA'))
        with pytest.raises(ValueError, match='集合不完整'):
            await live.execute()
        assert await live.latest.browse() == saved
        monkeypatch.setattr('empire.features.yuanhang_level1.query.datetime', AuctionClock)
        watched = {'600000.SH'}
        assert 'issue' in await live.latest.watch(watched)
        with pytest.raises(ValueError, match='证券身份'):
            await live.execute()
        sample = await live.latest.watch(watched)
        assert sample['rows'] == {'600000.SH': dict(latest='10', previous_close='9', volume='100')}
        assert 0 < await redis.client.ttl(live.latest.watch_key) <= 60
        assert not await live.latest.save_watch({'600000.SH': {'latest': 50}}, '2025-01-01T00:00:00+00:00')
        assert await live.latest.watch(watched) == sample
        assert 'issue' in await live.latest.watch({'600000.SH', '600519.SH'})
        with pytest.raises(ValueError, match='集合不完整'):
            await live.execute()
        assert await live.latest.watch(watched) == sample
        assert await live.latest.browse() == saved
        await redis.client.hset(live.latest.watch_key, 'observed_at', '2026-03-06T01:19:29+00:00')
        stale = await live.latest.watch(watched)
        assert '过期' in stale['issue'] and 'rows' not in stale
        await redis.client.hset(live.latest.watch_key, 'observed_at', '2026-03-06T01:21:00+00:00')
        assert '异常' in (await live.latest.watch(watched))['issue']
        live.latest.interest_until = 0
        assert not live.latest.watched_codes()
        assert await redis.client.xlen(redis.stream) == 0
        assert await original_read(lambda c: c.execute(text('SELECT COUNT(*) FROM yuanhang_level1_day')).scalar()) == 0
    finally:
        await manager.shutdown()
