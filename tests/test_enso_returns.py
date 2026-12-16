from datetime import date, datetime

import pytest
from sqlalchemy import create_engine

from empire.features.adjustment import api as adjustment
from empire.features.observation_calendar import enso_returns as study


def test_daily_forward_candles_share_latest_close_and_preserve_sparse_sessions():
    days = [f'2020-02-{i:02d}' for i in range(3, 8)]
    prices = [dict(date=days[i], **dict.fromkeys(('open', 'high', 'low', 'close'), price))
              for i, price in [(0, '12'), (1, '12'), (3, '6'), (4, '7')]]
    split = [days[3], '1', '0', '0', '0', '0']
    result = adjustment.forward_series(prices, [split], days)
    assert result['bars'] == [[days[0], 6, 6, 6, 6], [days[1], 6, 6, 6, 6],
                              [days[2], '无归档报价'], [days[3], 6, 6, 6, 6], [days[4], 7, 7, 7, 7]]
    assert result['anchor'] == days[-1] and result['verified_from'] == days[0]
    missing = [days[2], '0', '0', '0', '0', '1']
    partial = adjustment.forward_series(prices, [missing, split], days)
    assert partial['missing_actions'] == [days[2]]
    assert partial['verified_from'] == days[3]
    assert partial['bars'][:2] == [[days[0], '权息缺口'], [days[1], '权息缺口']]
    assert partial['bars'][2:] == result['bars'][2:]


def test_cycles_limit_members_and_map_season_ends_to_sessions(monkeypatch):
    with pytest.raises(ValueError, match='图谱'):
        study.read_stock_cycles(None, '000001.SZ')
    monkeypatch.setattr(study, 'read_trade_day_cutoff', lambda *_: (datetime(2024, 2, 5), ''))
    def history(conn, code, cutoff):
        assert cutoff == date(2024, 2, 5)
        return {'anchor': '2024-02-02'}
    monkeypatch.setattr(study, 'full_forward_history', history)
    monkeypatch.setattr(study, 'inventory', lambda: dict(retrieved='2024-02-05', through='2023-12',
        events=[dict(start='2023-08', last='2023-12', open=True, peak=2.1)]))
    def ends(conn, months):
        assert months == {date(2023, 9, 1), date(2024, 1, 1)}
        return {date(2023, 9, 1): date(2023, 9, 28), date(2024, 1, 1): date(2024, 1, 31)}
    monkeypatch.setattr(study, 'month_ends', ends)
    result = study.read_stock_cycles(None, '600737.SH')
    assert result['cycles'][0]['ongoing']
    assert result['cycles'][0]['entry'] == date(2023, 9, 28)
    assert result['cycles'][0]['exit'] == date(2024, 1, 31)


def test_adjusted_window_includes_split_and_keeps_missing_endpoint(monkeypatch):
    start, end, late = date(2020, 1, 31), date(2020, 2, 28), date(2020, 3, 31)
    actions = [[end.isoformat(), '1', '0', '0', '0', '0']]
    prices = [dict(date=d.isoformat(), **dict.fromkeys(('open','high','low','close'), price))
              for d, price in ((start,'10'), (end,'6'))]
    monkeypatch.setattr(adjustment, 'events', lambda *args: (actions, []))
    monkeypatch.setattr(adjustment, 'close_prices', lambda *args: (prices, []))
    result = adjustment.window_returns(None, 'A.SH', [(start,end),(start,late)])
    assert result[start,end] == (20, None)
    assert result[start,late][0] is None


def test_onset_fifth_and_matched_seasons_measure_after_the_last_observation_month():
    event = {'months': ['2022-10','2022-11','2022-12','2023-01','2023-02','2023-03','2023-04']}
    assert study.event_window(event,1,3) == (date(2022,11,1),date(2023,2,1))
    assert study.event_window(event,5,6) == (date(2023,3,1),date(2023,9,1))
    assert study.event_window(event,7,12) == (date(2023,5,1),date(2024,5,1))


def test_remaining_aligns_market_sessions_and_rejects_missing_calendar_or_short_samples(monkeypatch):
    from datetime import timedelta

    events = [dict(start=f'{y}-01', months=[f'{y}-01'], open=y == 2024) for y in range(2020, 2025)]
    monkeypatch.setattr(study, 'inventory', lambda: dict(events=events))
    monkeypatch.setattr(study, 'read_trade_day_cutoff', lambda *_: (datetime(2024, 3, 6), ''))
    def returns(conn, code, windows):
        assert code == '600025.SH'
        return {w: ((None, '端点缺价') if w[0].year == 2023 else (10*(w[0].year-2021), None)) for w in windows}
    monkeypatch.setattr(study, 'window_returns', returns)
    monkeypatch.setattr(study, 'observation_codes', lambda: {'600025.SH'})
    monkeypatch.setattr(study, 'full_forward_history', lambda *args, **kwargs: dict(anchor='2024-03-05'))
    with create_engine('sqlite://').connect() as c:
        c.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT PRIMARY KEY,is_trade INT)')
        c.exec_driver_sql('CREATE TABLE yuanhang_daily_price(trade_date TEXT)')
        c.exec_driver_sql("INSERT INTO yuanhang_daily_price VALUES ('2024-03-06')")
        for year in range(2020, 2025):
            start = date(year, 2, 1)
            dates = [start+timedelta(days=i) for i in range((date(year, 8, 31)-start).days+1)]
            c.exec_driver_sql('INSERT INTO trade_calendar VALUES (?,?)', [(d.isoformat(), int(d.weekday()<5)) for d in dates])
        result = study.read_remaining(c)
        r = result['stocks']['600025.SH']
        assert result['holding'] == 127
        assert r['scenarios']['issue'] == '缺少本次收盘价'
        assert (result['elapsed'], r['count'], r['up'], r['typical'], r['worst']) == (4, 3, 1, 0, -10)
        assert (r['progress'], r['paired_count'], r['prior_median']) == (30, 3, 0)
        assert (r['rows'][0]['anchor'], r['rows'][0]['prior']) == (date(2020, 2, 28), -10)
        assert r['rows'][0]['entry'] == date(2020, 3, 5) and r['rows'][-1]['reason'] == '端点缺价'
        c.exec_driver_sql("DELETE FROM trade_calendar WHERE trade_date='2020-03-01'")
        short = study.read_remaining(c)['stocks']['600025.SH']
        assert short['count'] == 2 and short['typical'] is None
        assert short['paired_count'] == 2 and short['prior_median'] is None
        c.exec_driver_sql("DELETE FROM trade_calendar WHERE trade_date='2024-03-03'")
        assert study.read_remaining(c)['issue'] == '本轮交易日历不完整'
        c.exec_driver_sql("UPDATE yuanhang_daily_price SET trade_date='2024-03-05'")
        assert study.read_remaining(c)['issue'] == '等待最新收盘行情'


def test_scenarios_keep_session_gaps_and_reject_short_windows(monkeypatch):
    day = date(2024, 2, 29)
    bars = [[str(i), 0, 0, 0, 100 if i % 2 else 110] for i in range(256)]
    bars[4] = ['4', '无归档报价']

    def history(conn, code, cutoff, *, lower):
        assert cutoff == day and lower == date(2019, 2, 28)
        return dict(anchor=day.isoformat(), bars=bars)

    monkeypatch.setattr(study, 'full_forward_history', history)
    result = study.rolling_scenarios(None, '600025.SH', day, 2)
    assert result == dict(count=252, low=0, lower_quartile=0, base_low=0, middle=0, base_high=0,
                          upper_quartile=0, high=0, recent_low=100, recent_high=110, recent_count=251)
    bars.pop()
    assert '251' in study.rolling_scenarios(None, '600025.SH', day, 2)['issue']
    assert '日历' in study.rolling_scenarios(None, '600025.SH', day, None)['issue']


def test_price_bands_share_the_same_adjusted_windows_and_recent_range(monkeypatch):
    day = date(2026, 12, 11)
    prices = [100.] * 253 + list(range(20, 273))
    bars = [[str(i), p, p, p, p] for i, p in enumerate(prices)]
    monkeypatch.setattr(study, 'full_forward_history', lambda *args, **kw: dict(anchor=day.isoformat(), bars=bars))
    result = study.rolling_scenarios(None, '000792.SZ', day, 253)
    for key, percentile in [('low', .10), ('lower_quartile', .25), ('base_low', .40), ('middle', .50),
                             ('base_high', .60), ('upper_quartile', .75), ('high', .90)]:
        assert result[key] == pytest.approx(-80 + 252 * percentile)
    assert (result['recent_low'], result['recent_high'], result['recent_count']) == (21, 272, 252)


def test_missing_early_price_keeps_subsequent_sample_but_excludes_progress_pair(monkeypatch):
    periods = [dict(event=str(year), anchor=date(year, 2, 28), entry=date(year, 3, 1), end=date(year, 8, 31))
               for year in (2020, 2021, 2022)]
    current = date(2026, 2, 27), date(2026, 3, 2)
    windows = {current}
    for row in periods:
        windows.update([(row['anchor'], row['entry']), (row['entry'], row['end'])])
    values = dict.fromkeys(windows, (8, None))
    values[periods[1]['anchor'], periods[1]['entry']] = None, '起算缺价'
    values[current] = None, '本轮起算缺价'
    monkeypatch.setattr(study, 'window_returns', lambda *args: values)
    result = study.remaining_stock(None, '000792.SZ', periods, windows, current)
    assert result['count'] == 3 and result['typical'] == 8
    assert result['paired_count'] == 2 and result['prior_median'] is None
    assert result['rows'][1]['prior_reason'] == '起算缺价'
    assert result['progress'] is None and result['progress_reason'] == '本轮起算缺价'


def test_historical_aggregation_ignores_open_episodes_single_stock_and_missing_benchmark(monkeypatch):
    def event(year, ongoing=False):
        months = [f'{year}-{i:02d}' for i in range(1,7)]
        return dict(start=months[0], last=months[-1], months=months, open=ongoing)
    monkeypatch.setattr(study, 'inventory', lambda: dict(retrieved='2026-12-06',
                        events=[event(2018),event(2019),event(2020),event(2021,True)]))
    monkeypatch.setattr(study, 'read_trade_day_cutoff', lambda *_: (datetime(2021,12,31), ''))
    monkeypatch.setattr(study, 'LINES', [('组', '', [('A',''),('B',''),('C','')])])
    values = {'A':[0, 20, 100, 500], 'B':[20, 40, None, 500], 'C':[None, 60, None, 500]}
    def returns(conn, code, windows):
        return {(s,e):(values[code][s.year-2018],None) for s,e in windows}
    monkeypatch.setattr(study,'window_returns',returns)
    from calendar import monthrange

    with create_engine('sqlite://').connect() as conn:
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT,is_trade INT)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT,name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_index_daily_price(index_code TEXT,trade_date TEXT,close REAL)')
        for y in range(2018,2022):
            for m in (2,3):
                for d in range(1,monthrange(y,m)[1]+1):
                    day=date(y,m,d)
                    conn.exec_driver_sql('INSERT INTO trade_calendar VALUES (?,?)',(day.isoformat(),int(day.weekday()<5)))
        conn.exec_driver_sql("INSERT INTO yuanhang_index_daily_price VALUES "
                             "('1B0300','2019-02-28',100),('1B0300','2019-03-29',125)")
        result=study.read_returns(conn,'onset',1)
        summary=result['summary'][0]
        assert (summary['count'],summary['up'],summary['change']) == (2,2,25)
        assert (summary['paired'],summary['beat'],summary['excess']) == pytest.approx((1,1,15))
        conn.exec_driver_sql("DELETE FROM trade_calendar WHERE trade_date='2018-02-01'")
        assert study.read_returns(conn,'onset',1)['rows'][0]['issue'] == '交易日历缺失'
