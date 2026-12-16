import asyncio
import struct
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import OperationalError

from empire.contracts.collector import NEXT_MAINTENANCE_DUE
from empire.core.time import CHINA
from empire.features.yuanhang_level1.tasks import Daily, live_groups, pack_days, unpack_days
from empire.plugins.infra.http import HttpService
from empire.sources.yuanhang_level1 import (
    QUOTE,
    history_query,
    inspect_history,
    inspect_trend,
    live_query,
    observations,
    quote,
)
from empire.sources.yuanhang_wire import EmptyHistoryResponse


@pytest.mark.parametrize('code,invalidated,attempts', [
    (2013, True, 2), (2006, True, 2), (2013, False, 1), (1205, True, 1),
])
async def test_daily_plan_retries_only_disconnected_reads(code, invalidated, attempts):
    daily = Daily()
    args = (date(2023, 11, 28), False, ['000001.SZ'])
    failure = OperationalError('SELECT', {}, Exception(code, 'failed'), connection_invalidated=invalidated)
    daily.query = AsyncMock()
    daily.query.units.side_effect = failure
    with pytest.raises(OperationalError):
        await daily.plan_day(*args)
    assert daily.query.units.await_count == attempts
    assert all(call.args == args for call in daily.query.units.await_args_list)


async def test_daily_plan_returns_complete_result_after_disconnect():
    daily = Daily()
    day = date(2023, 11, 28)
    units = [('000001.SZ', 'USZA', day, ())]
    daily.query = AsyncMock()
    daily.query.units.side_effect = [
        OperationalError('SELECT', {}, Exception(2013, 'timed out'), connection_invalidated=True), units,
    ]
    assert await daily.plan_day(day, False, []) == units
    assert daily.query.units.await_count == 2


@pytest.mark.parametrize('mode', ['cancel', 'due', 'exhausted', 'partial', 'mid_round_due', 'staggered'])
async def test_empty_group_wait_is_bounded_and_preserves_unresolved_positions(monkeypatch, mode):
    daily = Daily()
    daily.http = HttpService(None, 'test', {})
    daily.http.parallelism = AsyncMock(return_value=4)
    daily.request_retries = 30
    day = date(2024, 5, 30)
    units = [(f'60000{i}.SH', 'USHA', day, ()) for i in range(4)]
    delays, seen = [], []

    async def wait(seconds):
        assert daily.http.buffer_budget.used == 0
        assert daily.stats['status'] == 'waiting_replay'
        assert '复查' in daily.stats['message'] and '2024-05-30' in daily.stats['current_unit']
        delays.append(seconds)
        if mode == 'cancel':
            raise asyncio.CancelledError

    async def download(unit, *, aliases, reservation):
        if mode == 'partial' and delays and unit in (units[1], units[3]):
            return None, 'block', unit[0]
        if mode == 'staggered' and len(delays) >= 5:
            return None, 'block', unit[0]
        raise EmptyHistoryResponse(1, 205)

    async def consume():
        async for index, read in daily.day_reads(units, {}, 0, ''):
            seen.append((index, read is not None))

    monkeypatch.setattr('empire.features.yuanhang_level1.tasks.sleep', wait)
    monkeypatch.setattr(daily, 'download', download)
    def schedule(now):
        if mode == 'due' or (mode == 'mid_round_due' and len(delays) == 4):
            return now + 60
        return None

    token = NEXT_MAINTENANCE_DUE.set(schedule)
    try:
        if mode == 'cancel':
            with pytest.raises(asyncio.CancelledError):
                await consume()
            assert delays == [60] and not seen
        elif mode == 'partial':
            await consume()
            assert delays == [60] and seen == [(0, False), (1, True), (2, False), (3, True)]
        elif mode == 'staggered':
            await consume()
            assert delays == [60, 120, 240, 160, 160]
            assert seen == [(0, False), (1, True), (2, True), (3, True)]
        else:
            with pytest.raises(ValueError, match='600002.SH.*连续3个证券日'):
                await consume()
            assert seen == [(0, False), (1, False), (2, False)]
            expected = [60, 120, 240] + [160] * 3 + [320] * 3 + [600] * 39
            assert delays == {'due': [], 'mid_round_due': expected[:4]}.get(mode, expected)
        assert daily.http.buffer_budget.used == 0
        assert daily.stats['status'] != 'waiting_replay' and not daily.stats.get('message')
    finally:
        NEXT_MAINTENANCE_DUE.reset(token)
        await daily.http.close()


@pytest.mark.parametrize('prior,blocked,rounds', [(0, 6, 0), (8, 7, 0), (0, 24, 1), (1, 24, 2)])
async def test_daily_checks_later_stocks_before_waiting(monkeypatch, prior, blocked, rounds):
    daily = Daily()
    daily.http = HttpService(None, 'test', {})
    daily.http.parallelism = AsyncMock(return_value=3)
    daily.request_retries = rounds or 1
    day = date(2023, 12, 12)
    units = [(f'{i:06}.SZ', 'USZA', day, ()) for i in range(48)]
    delays, seen, calls = [], [], []

    async def wait(seconds):
        assert daily.http.buffer_budget.used == 0
        assert '连续24只' in daily.stats['current_unit']
        delays.append(seconds)

    async def download(unit, *, aliases, reservation):
        code = int(unit[0][:6])
        calls.append((len(delays), code))
        if code < prior + blocked and len(delays) < max(1, rounds):
            raise EmptyHistoryResponse(1, 205)
        return None, 'block', unit[0]

    monkeypatch.setattr(daily, 'download', download)
    monkeypatch.setattr('empire.features.yuanhang_level1.tasks.sleep', wait)
    try:
        async for index, read in daily.day_reads(units, {}, prior, '000007.SZ' if prior else ''):
            seen.append((index, read is not None))
        assert delays == [60, 120][:rounds]
        missing = 21 if rounds == 1 else prior + blocked
        assert seen == [(index, index >= missing) for index in range(len(units))]
        if rounds == 2:
            assert sorted(i for attempt, i in calls if attempt == 1) == list(range(19, 25))
            assert sorted(i for attempt, i in calls if attempt == 2) == list(range(25, 48))
        elif rounds == 1:
            assert sorted(i for attempt, i in calls if attempt == 1) == list(range(21, 48))
        else:
            assert sorted(i for _, i in calls) == list(range(48))
        assert daily.http.buffer_budget.used == 0
    finally:
        await daily.http.close()


async def test_replay_wait_does_not_record_unchecked_stocks_at_schedule_boundary(monkeypatch):
    daily = Daily()
    daily.http = HttpService(None, 'test', {})
    daily.http.parallelism = AsyncMock(return_value=1)
    units = [(f'{i:06}.SZ', 'USZA', date(2023, 12, 12), ()) for i in range(48)]
    monkeypatch.setattr(daily, 'download', AsyncMock(side_effect=EmptyHistoryResponse(1, 205)))
    wait = AsyncMock()
    monkeypatch.setattr('empire.features.yuanhang_level1.tasks.sleep', wait)
    token = NEXT_MAINTENANCE_DUE.set(lambda now: now + 100)
    seen = []
    try:
        with pytest.raises(ValueError, match='连续24个证券日'):
            async for index, read in daily.day_reads(units, {}, 0, '000000.SZ'):
                assert read is None
                seen.append(index)
        wait.assert_awaited_once_with(60)
        assert seen == list(range(24))
        assert daily.download.await_count == 24 + 6
        assert daily.http.buffer_budget.used == 0
    finally:
        NEXT_MAINTENANCE_DUE.reset(token)
        await daily.http.close()


async def test_bse_empty_without_mainland_evidence_keeps_outage_guard(monkeypatch):
    daily = Daily()
    daily.http = HttpService(None, 'test', {})
    daily.http.parallelism = AsyncMock(return_value=4)
    daily.query = AsyncMock()
    daily.query.read.return_value = False
    daily.request_retries = 0
    units = [(f'92000{i}.BJ', 'USTM', date(2024, 5, 30), ()) for i in range(4)]
    monkeypatch.setattr(daily, 'download', AsyncMock(side_effect=EmptyHistoryResponse(1, 205)))
    seen = []
    try:
        with pytest.raises(ValueError, match='连续3个证券日'):
            async for index, read in daily.day_reads(units, {}, 0, ''):
                assert read is None
                seen.append(index)
        assert seen == [0, 1, 2]
        daily.query.read.assert_awaited_once()
        assert daily.http.buffer_budget.used == 0
    finally:
        await daily.http.close()


def test_frozen_calendar_fits_ingest_checkpoint():
    days = [date(2021, 1, 1) + timedelta(days=i) for i in reversed(range(3600))]
    packed = pack_days(days)
    assert len(packed) < 16384 - 1024
    assert unpack_days(packed) == days


def packet(request_id, rows):
    fields = tuple(rows[0])
    descriptors = bytearray()
    content = bytearray()
    for field in fields:
        kind = {5: 1, 1: 4}.get(field, 2)
        descriptors.extend(struct.pack('<IBBH', field, kind, 0, 16 if field == 5 else 4))
    for row in rows:
        for field in fields:
            value = row[field]
            if field == 5:
                content.extend(value.encode().ljust(16, b'\0'))
            else:
                content.extend(struct.pack('<I', 0xffffffff if value is None else value))
    extra = struct.pack('<IBBH16s', 5, 1, 0, 16, b'USHA600000') if request_id in (205, 207) else b''
    table = b'hx1.0\0' + struct.pack('<iIHHI', len(rows), 22 + len(descriptors),
                                    len(content) // len(rows), len(fields), len(extra))
    table += descriptors + content + extra
    return struct.pack('<HiIHiBI', 17, 1, request_id, 1, len(table) + 4, 1, len(table)) + table


def test_live_preserves_order_nulls_and_auction_availability():
    row = dict.fromkeys(QUOTE, 0)
    row.update({5: 'USHA600000', 6: 9, 24: 10, 25: 100, 26: None, 27: None, 30: 11,
                31: 200, 150: 8, 152: 14, 68763: 500, 68758: 5000, 56: None})
    data = observations(packet(200, [row]), ['600000.SH'], 'USHA')['600000.SH']
    assert data['bids'][0] == (10, 100)
    assert data['bids'][1] == (None, None)
    assert data['bids'][3] == (8, 0)
    assert data['asks'][3] == (14, 0)
    assert data['auction'] == {'open_volume': 500, 'open_amount': 5000}
    assert data['source_clock'] == {56: None}
    assert data['previous_close'] == 9


def test_watch_batch_is_disjoint_from_the_rest_of_the_pool():
    pool = [(f'{i:06d}.SZ', 'USZA') for i in range(1, 204)] + [('600025.SH', 'USHA')]
    groups = live_groups(pool, {'000003.SZ', '600025.SH'})
    assert groups[:2] == [('USZA', ('000003.SZ',)), ('USHA', ('600025.SH',))]
    assert sorted(code for _, batch in groups for code in batch) == sorted(code for code, _ in pool)
    assert max(len(batch) for _, batch in groups) == 100


def test_live_missing_security_identifies_market_and_code():
    row = dict.fromkeys(QUOTE, 0) | {5: 'USZA002716'}
    with pytest.raises(ValueError, match=r'USZA，请求 2，返回 1，缺少 1 只：002717\.SZ'):
        observations(packet(200, [row]), ['002716.SZ', '002717.SZ'], 'USZA')


def test_invalid_live_batches():
    row = dict.fromkeys(QUOTE, 0) | {5: 'USHA600000'}
    for batch in ([row], [row, row], [row, row | {5: 'USZA000001'}]):
        with pytest.raises(ValueError, match='证券'):
            observations(packet(200, batch), ['600000.SH', '600519.SH'], 'USHA')
    with pytest.raises(ValueError, match='乱序'):
        quote(dict.fromkeys(QUOTE, Decimal(0)) | {24: Decimal(9), 26: Decimal(10)})
    with pytest.raises(ValueError, match='缺少'):
        quote({10: Decimal(12)})


def test_ignored_date_and_omitted_best_prices():
    rows = []
    for hour, minute in [(9, 15), (10, 0), (14, 58)]:
        stamp = datetime(2026, 12, 11, hour, minute, tzinfo=CHINA)
        rows.append({1: int(stamp.timestamp()), 10: 10, 13: 0, 19: None,
                     **{k: 0 for k in QUOTE if k not in (10, 13, 19, 24, 30)}})
    body = packet(205, rows)
    report = inspect_history(body, '600000.SH', 'USHA', date(2021, 1, 4))
    assert report['issues'] == ['日期不符', '缺少必要字段']
    assert report['missing'] == [24, 30]
    assert report['phases'] == ['closing', 'continuous', 'opening']
    with pytest.raises(ValueError, match='身份'):
        inspect_history(body, '600519.SH', 'USHA', date(2026, 12, 11))


def test_trend_is_independent_of_tick_clock():
    row = {1: 126952384, 10: 10, 13: 100, 19: 1000, 24: 9, 25: None}
    report = inspect_trend(packet(207, [row]), '600000.SH', 'USHA')
    assert report['close'] == 10
    assert report['populated_levels'] == 1
    assert 25 not in report['missing'] and 30 in report['missing']


def test_queries_use_market_and_day():
    request = history_query('600000.SH', 'USHA', date(2021, 1, 4))
    assert b'date=20210104&' in request
    assert b'&start=-10000&end=1609809300&tracedetail=1&' in request
    assert b'codelist=920001&' in live_query(['920001.BJ'], 'USTM')
    with pytest.raises(ValueError):
        history_query('600000.SH', 'USHA', date(2020, 12, 31))
    with pytest.raises(ValueError):
        live_query(['000001.SZ', '600000.SH'], 'USHA')


def test_replay_day_header_is_checked_and_native_best_prices_are_mapped():
    day = date(2026, 3, 6)
    values = {key: 0 for key in QUOTE if key not in (24, 30)}
    values.update({20: 10, 21: 11})
    frames = [values | {1: int(datetime(2026, 3, 6, h, m, tzinfo=CHINA).timestamp())}
              for h, m in [(9, 15), (9, 30), (14, 58), (15, 0)]]
    packet_day = packet(205, [values | {1: 2**31 + 20260306}, *frames])
    report = inspect_history(packet_day, '600000.SH', 'USHA', day)
    assert report['rows'] == 4 and report['issues'] == []
    with pytest.raises(ValueError, match='日期标记'):
        inspect_history(packet_day, '600000.SH', 'USHA', date(2026, 3, 5))
