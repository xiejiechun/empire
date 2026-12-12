from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, text

from empire.features.market_review.factor_research import accumulate, research, segment
from empire.features.market_review.screener import screen
from tests.stock_factor_fixture import create_factor_sources


def test_groups_include_ties_missing_outcomes_and_equal_days():
    p = segment(['a', 'b'])
    accumulate(p, [(v, v) for v in range(5)] + [(0, None), (None, 300)])
    assert p['groups'][0] == dict(selected=2, observed=1, means=[0])
    assert p['sample'] == 7 and p['valid'] == 6
    accumulate(p, [(0, 100)] * 5)
    assert p['grouped_days'] == 1 and p['groups'][0]['observed'] == 1


def test_research_point_in_time_and_screen_handoff():
    first = date(2026, 1, 1)
    days = [(first + timedelta(days=i)).isoformat() for i in range(23)]
    with create_engine('sqlite://').begin() as conn:
        create_factor_sources(conn)
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INT)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT,name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(trade_date TEXT, unified_code TEXT, '
                             'open REAL, close REAL, high REAL, low REAL, volume_shares REAL, amount_yuan REAL)')
        for i, day in enumerate(days):
            conn.execute(text('INSERT INTO trade_calendar VALUES (:day,1)'),dict(day=day))
            for n in range(10):
                # A signal-day stock with no next-day observation must keep its membership.
                if i == 21 and n == 9:
                    continue
                code = str(n) + '.SZ'
                conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:d,:c,100,:p,110,95,:v,100)'),
                             dict(d=day,c=code,p=100+n if i < 22 else 1000,v=n+1))
        args = dict(date_end=days[21], count=20, key='volume', custom=[], market='SZ')
        from sqlalchemy import event
        statements = []
        event.listen(conn, 'before_cursor_execute', lambda *args: statements.append(args[2]))
        report = research(conn, **args)
        assert len(statements) <= 5  # calendar and two bounded blocks per series
        early, late = report['train'], report['holdout']
        assert [early['start'],early['end'],late['start'],late['end']] == [days[i] for i in (1,13,14,20)]
        assert early['groups'][4]['average'] == 8.5
        assert late['groups'][4] == dict(selected=14, observed=13, days=7, average=(6*8.5+8)/7)
        signals = screen(conn, days[20], 'volume', True, 1, rules=[dict(key='volume',mode='percentile',low=80)],
                         match='all',custom=[],outcome=True,market='SZ',research_group=True)
        assert signals['total'] == 2 and signals['outcome']['average'] == 8
        assert research(conn, **{**args, 'market':'BJ'})['holdout']['groups'][4]['average'] is None
        assert report['method'] == 3 and report['unknown_days'] == 18
        assert report['regimes']['narrow']['holdout']['paired_days'] == 2
        assert report['regimes']['broad']['holdout']['paired_days'] == 0
        # One of two markets is strong. SH and SZ use the same overall environment.
        for i, day in enumerate(days[:21]):
            for n in range(10):
                conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:day,:code,1,:v,21,1,1,1)'),
                             dict(day=day,code=str(n)+'.SH',v=i+1))
        params = dict(rules=[],match='all',custom=[],outcome=False,market='SZ')
        passing = screen(conn, days[20], 'volume', True, 1, environment='broad', **params)
        assert passing['total'] == 10 and passing['breadth']['percent'] == 50
        assert screen(conn, days[20], 'volume', True, 1, environment='narrow', **params)['total'] == 0
        assert screen(conn, days[10], 'volume', True, 1, environment='narrow', **params)['total'] == 0
        revised = research(conn, **args)
        assert revised['regimes']['broad']['holdout']['paired_days'] == 2
        assert revised['regimes']['broad']['holdout']['spread'] == pytest.approx((8+7.5)/2)
        conn.execute(text('DELETE FROM yuanhang_daily_price WHERE unified_code=:c AND trade_date=:d'),
                     dict(c='1.SH',d=days[10]))
        after_gap = screen(conn, days[20], 'volume', True, 1, environment='narrow', **params)
        assert after_gap['breadth']['valid'] == 19 and after_gap['total'] == 10
        with pytest.raises(InterruptedError):
            research(conn, **args, stopped=lambda: True)
        conn.exec_driver_sql("DELETE FROM trade_calendar WHERE trade_date='2026-01-10'")
        with pytest.raises(ValueError, match='日历'):
            research(conn, **args)



def test_open_to_open_uses_two_following_sessions_and_purges_boundary():
    start = date(2026, 2, 1)
    days = [(start + timedelta(days=i)).isoformat() for i in range(26)]
    trading = [day for day in days if day != days[10]]
    with create_engine('sqlite://').begin() as conn:
        create_factor_sources(conn)
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INT)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT,name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(trade_date TEXT, unified_code TEXT, '
                             'open REAL, close REAL, high REAL, low REAL, volume_shares REAL, amount_yuan REAL)')
        for day in days:
            conn.execute(text('INSERT INTO trade_calendar VALUES (:d,:t)'), dict(d=day, t=int(day in trading)))
        for i, day in enumerate(trading):
            for n in range(10):
                opening = 100 + i * n if i < 24 else 9999
                volume = 0 if i == 23 and n == 9 else n + 1
                conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:d,:code,:o,10,:o,1,:v,10)'),
                             dict(d=day, code=f'{n}.SZ', o=opening, v=volume))
        args = dict(date_end=trading[23], count=20, key='volume', custom=[], market='SZ', return_window='open_to_open')
        result = research(conn, **args)
        assert result['return_window'] == 'open_to_open' and result['method'] == 3
        assert result['train']['start'] == trading[1] and result['train']['end'] == trading[13]
        assert result['gap_day'] == trading[14] and result['holdout']['start'] == trading[15]
        assert result['holdout']['end'] == trading[21]
        high = result['holdout']['groups'][4]
        assert (high['selected'], high['observed']) == (14, 13)
        plan = dict(rules=[dict(key='volume', mode='percentile', low=80)], match='all', custom=[], market='SZ',
                    outcome=True, return_window='open_to_open', research_group=True)
        daily = [screen(conn, d, 'volume', True, 1, **plan)['outcome'] for d in trading[15:22]]
        assert (daily[-1]['date'], daily[-1]['exit_day'], daily[-1]['valid']) == (trading[22], trading[23], 1)
        assert daily[-1]['average'] == pytest.approx(800 / (100 + 22 * 8))
        assert high['average'] == pytest.approx(sum(r['average'] for r in daily) / len(daily))
        missing = screen(conn, trading[-2], 'volume', True, 1, **plan)['outcome']
        assert missing['exit_day'] is None and missing['average'] is None
        with pytest.raises(ValueError, match='日历'):
            research(conn, **{**args, 'date_end': trading[21]})
