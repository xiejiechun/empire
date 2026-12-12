from datetime import date, timedelta
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text

from empire.desktop_bridge.operations import execute
from empire.desktop_bridge.schemas import READS, WRITES, StockScreen, VolumeComparison
from empire.features.market_review.screener import screen
from empire.features.market_review.volume_comparison import compare_volume
from tests.stock_factor_fixture import create_factor_sources


@pytest.mark.asyncio
async def test_signed_thresholds_and_read_only_dispatch():
    from types import SimpleNamespace
    values = dict(date='2026-12-01', momentum_min=-2, volume_cut=1.5)
    assert READS['stocks.compare_volume'] is VolumeComparison and 'stocks.compare_volume' not in WRITES
    for change in [dict(date='2026-02-31'), dict(count=800), dict(volume_cut=float('nan')), dict(outcome=True),
                   dict(mode='forward_v1', count=60), dict(mode='unknown'), dict(detail={}),
                   dict(detail={'signal': '2026-02-31'}), dict(detail={'signal': values['date'], 'page': 0}),
                   dict(mode='forward_v1', detail={'example_end': values['date']}),
                   dict(mode='forward_v1', detail={'signal': '2026-11-01', 'example_end': '2026-11-05'})]:
        with pytest.raises(ValidationError):
            VolumeComparison(**{**values, **change})
    params = VolumeComparison(**values).model_dump()
    query = AsyncMock(return_value={'days': []})
    registry = SimpleNamespace(get=lambda key: SimpleNamespace(compare_volume=query))
    runtime = SimpleNamespace(manager=SimpleNamespace(registry=registry))
    assert await execute(runtime, 'stocks.compare_volume', params) == {'days': []}
    query.assert_awaited_once_with(**params)


def test_pairing_boundaries_missing_quotes_calendar_and_cutoff():
    days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(42)]
    with create_engine('sqlite://').begin() as conn:
        create_factor_sources(conn)
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INTEGER)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT, name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT,trade_date TEXT,open REAL,'
                             'close REAL,high REAL,low REAL,volume_shares REAL,amount_yuan REAL)')
        for i, day in enumerate(days):
            conn.execute(text('INSERT INTO trade_calendar VALUES (:d,1)'), dict(d=day))
            for code in ('A.SZ', 'B.SZ', 'C.SZ', 'D.SZ', 'E.SZ', 'F.SH'):
                if (code, i) in [('D.SZ', 37), ('E.SZ', 39)]:
                    continue
                close = {('A.SZ', 39): 110, ('B.SZ', 39): 90, ('A.SZ', 40): 80, ('C.SZ', 40): 105}.get((code, i), 100)
                vol = {('A.SZ', 38): 150, ('A.SZ', 39): 165, ('F.SH', 38): 300}.get((code, i), 100)
                conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:c,:d,100,:p,110,80,:v,1000)'),
                             dict(c=code, d=day, p=close, v=vol))
        params = VolumeComparison(date=days[40], market='SZ', momentum_min=0, volume_cut=1.5).model_dump()
        def read(**changes):
            return compare_volume(conn, **{**params, 'stopped': lambda: False, **changes})
        result = read()
        a, b = result['days'][-2:]
        assert [a['date'], b['following']] == [days[38], days[40]]
        assert a['selected'] == [1, 3] and a['observed'] == [1, 2] and a['volume_missing'] == 1
        assert a['average'] == [10, -5] and b['average'] == [-20, 5]
        details = read(detail=dict(signal=days[38], group='reached', page=1))
        assert details['day'] == a and len(details['members']) == 1
        member = details['members'][0]
        assert (member['code'], member['entry'], member['exit'], member['gain'], member['net']) == ('A.SZ', 100, 110, 10, None)
        with pytest.raises(ValueError, match='信号日'):
            read(detail=dict(signal=days[40], group='reached', page=1))
        assert (result['paired'], result['leading'], result['spread'], result['average']) == (2, 1, -5, [-5, 0])
        rules = [dict(key='momentum', low=0), dict(key='volume_ratio', low=1.5)]
        for row in result['days']:
            actual = screen(conn, **StockScreen(date=row['date'], market='SZ', rules=rules, outcome=True).model_dump())
            assert [actual['total'], actual['outcome']['valid'], actual['outcome']['average']] == [
                row['selected'][0], row['observed'][0], row['average'][0]]
        conn.execute(text('UPDATE yuanhang_daily_price SET close=9999 WHERE trade_date=:d'), dict(d=days[41]))
        assert read() == result
        conn.execute(text("UPDATE yuanhang_daily_price SET high=99 WHERE unified_code='A.SZ' AND trade_date=:d"),
                     dict(d=days[40]))
        bad = read(detail=dict(signal=days[39], group='reached', page=1))['members'][0]
        assert bad['invalid_entry'] and bad['gain'] is None
        assert read(environment='broad')['paired'] == 0
        assert read(market='BJ')['days'][-1]['status'] == 'no_quotes'
        with pytest.raises(InterruptedError):
            read(stopped=lambda: True)
        conn.execute(text('DELETE FROM trade_calendar WHERE trade_date=:d'), dict(d=days[35]))
        with pytest.raises(ValueError, match='日历'):
            read()


def test_forward_period_does_not_move_or_use_unfinished_or_missing_quotes(monkeypatch):
    from empire.features.market_review import volume_comparison
    anchor = date(2026, 10, 30)  # Friday in the fixture calendar
    first, entry, exit_day = '2026-11-02', '2026-11-03', '2026-11-04'
    with create_engine('sqlite://').begin() as conn:
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INTEGER)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT, name TEXT)')
        conn.exec_driver_sql("INSERT INTO stock VALUES ('A.SZ', 'Named')")
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT,trade_date TEXT,open REAL,'
                             'close REAL,high REAL,low REAL,volume_shares REAL,amount_yuan REAL)')
        for i in range(-40, 43):
            d = anchor + timedelta(days=i)
            trading = d.weekday() < 5
            conn.execute(text('INSERT INTO trade_calendar VALUES (:d,:t)'), dict(d=d.isoformat(), t=trading))
            if trading:
                for code in ['A.SZ', 'B.SZ', 'C.SZ']:
                    opening = 110 if d.isoformat() == exit_day and code == 'A.SZ' else 100
                    vol = 150 if d.isoformat() == first and code == 'A.SZ' else 100
                    if d.isoformat() == exit_day and code == 'C.SZ':
                        vol = 0
                    conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:c,:d,:o,100,110,100,:v,1000)'),
                                 dict(c=code, d=d.isoformat(), o=opening, v=vol))

        def read(closed, **changes):
            monkeypatch.setattr(volume_comparison, '_closed_through', lambda: closed)
            params = dict(date=anchor.isoformat(), count=20, mode='forward_v1', market='all',
                          environment='all', momentum_min=0, volume_cut=1.5)
            return compare_volume(conn, **{**params, **changes}, stopped=lambda: False)

        before = read('2026-10-31')
        assert before['first'] == first and before['first_exit'] == exit_day and before['last'] == '2026-11-27'
        assert before['calendar_complete'] and before['days'] == [] and before['net_average'] == [None, None]
        waiting = read(entry)['days'][0]
        assert waiting['status'] == 'awaiting_exit' and waiting['selected'] == [1, 2] and waiting['observed'] == [0, 0]
        observed = read(exit_day)
        row = observed['days'][0]
        assert [row['date'], row['following'], row['exit_day']] == [first, entry, exit_day]
        assert row['average'] == [10, 0] and row['observed'] == [1, 1] and row['spread'] == 10
        assert observed['paired'] == observed['leading'] == 1
        assert observed['net_average'] == pytest.approx([100 * (110 * .999 / 100.1 - 1), 100 * (99.9 / 100.1 - 1)])
        def detail(closed, signal, group='reached', page=1, **params):
            return read(closed, detail=dict(signal=signal, group=group, page=page), **params)
        pending = detail(entry, first)['members'][0]
        assert (pending['code'], pending['name'], pending['entry'], pending['exit'], pending['gain']) == (
            'A.SZ', 'Named', 100, None, None)
        actual = detail(exit_day, first)
        assert actual['day'] == row
        assert actual['members'][0]['net'] == pytest.approx(observed['net_average'][0])
        monkeypatch.setattr(volume_comparison, 'PAGE_SIZE', 1)
        below = detail(exit_day, first, 'below')
        page2 = detail(exit_day, first, 'below', 2)
        assert below['day'] == page2['day'] == row
        assert [m['code'] for m in below['members'] + page2['members']] == ['B.SZ', 'C.SZ']
        absent = page2['members'][0]
        assert absent['name'] is None and absent['exit_volume'] == 0 and absent['gain'] is None and absent['net'] is None
        with pytest.raises(ValueError, match='信号日'):
            detail(entry, exit_day)
        with pytest.raises(ValueError, match='信号日'):
            detail(exit_day, anchor.isoformat())
        rehearsal = detail(exit_day, None, date='2026-11-05')
        assert rehearsal['example'] and rehearsal['latest'] == exit_day
        assert rehearsal['day'] == row and rehearsal['members'] == actual['members']
        assert detail('2026-12-09', None, date='2026-11-05') == rehearsal
        pinned = read('2026-12-09', date='2026-11-09', detail=dict(signal=None, example_end=exit_day,
                      group='reached', page=1))
        assert pinned == rehearsal
        assert detail(exit_day, None)['day']['exit_day'] < anchor.isoformat()
        final = read('2026-12-09')
        assert len(final['days']) == 20 and final['days'][0] == row and final['days'][-1]['date'] == before['last']
        assert read(exit_day, environment='broad')['days'][0]['status'] == 'environment'
        assert read(exit_day, market='SH')['days'][0]['status'] == 'no_quotes'
        conn.execute(text('DELETE FROM yuanhang_daily_price WHERE trade_date=:d'), dict(d=entry))
        missing = read(exit_day)['days']
        assert missing[0]['observed'] == [0, 0] and missing[1]['status'] == 'no_quotes'
        missing_entry = detail(exit_day, first)['members'][0]
        assert (missing_entry['entry'], missing_entry['exit'], missing_entry['gain']) == (None, 110, None)
        conn.execute(text('DELETE FROM yuanhang_daily_price WHERE trade_date>=:d'), dict(d=first))
        assert read(exit_day)['days'][0]['status'] == 'awaiting_signal'
        conn.execute(text('DELETE FROM trade_calendar WHERE trade_date=:d'), dict(d=entry))
        partial = read(exit_day)
        assert partial['calendar_complete'] is False and partial['last'] is None and len(partial['days']) == 1
