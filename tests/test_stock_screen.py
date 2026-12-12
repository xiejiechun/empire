import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text

from empire.desktop_bridge.schemas import StockScreen
from empire.features.market_review.screener import screen
from tests.stock_factor_fixture import create_factor_sources


def test_archived_stock_screen():
    with create_engine('sqlite://').begin() as conn:
        create_factor_sources(conn)
        conn.execute(text('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INTEGER)'))
        conn.execute(text("INSERT INTO trade_calendar VALUES ('2026-10-21',1),('2026-10-22',1),('2026-10-23',1)"))
        conn.execute(text('CREATE TABLE stock(unified_code TEXT, name TEXT)'))
        conn.execute(text('CREATE TABLE yuanhang_daily_price(unified_code TEXT, trade_date TEXT, '
                          'open REAL, close REAL, amount_yuan REAL, volume_shares REAL, high REAL, low REAL)'))
        conn.execute(text("INSERT INTO yuanhang_daily_price VALUES "
                          "('a','2026-10-22',10,11,10000,10000,11,9),('b','2026-10-22',10,9,NULL,NULL,11,9),"
                          "('c','2026-10-22',10,11,20000,20000,11,10),('d','2026-10-21',10,10,99999,0,10,10)"))

        def read(**params):
            return screen(conn, **StockScreen(**params).model_dump())

        result = read(rules=[{'key': 'amount', 'low': 1}, {'key': 'return', 'low': 10}], sort='return')
        assert (result['date'], result['sample'], result['total']) == ('2026-10-22', 3, 2)
        assert [row['unified_code'] for row in result['rows']] == ['a', 'c']
        assert [row['unified_code'] for row in read(descending=False)['rows']] == ['a', 'c', 'b']
        assert read(date='2026-10-20')['sample'] == 0
        assert [row['unified_code'] for row in read(rules=[{'key': 'volume', 'low': 1}, {'key': 'range', 'low': 15}, {'key': 'clv', 'low': 0}])['rows']] == ['a']
        assert {f['key']: f['valid'] for f in result['factors']} == {
            'amount': 2, 'return': 3, 'volume': 2, 'range': 3, 'clv': 3, 'volume_ratio': 0, 'amount_ratio': 0,
            'momentum': 0, 'breakout': 0, 'opening_gap': 0, 'vwap_deviation': 2,
            'ma_deviation': 0, 'mean_range': 0, 'float_turnover': 0, 'market_cap': 0,
            'financing_share': 0, 'lending_share': 0}
        # Percentiles use the entire selected market before any other rule or page.
        percentile = {'key': 'amount', 'mode': 'percentile', 'low': 50}
        median = read(sort='amount', rules=[percentile])
        assert float(median['distribution']['p50']) == 1.5
        assert [(row['unified_code'], row['checks']) for row in median['rows']] == [('c', [True])]
        assert float(median['thresholds'][0]['low']) == 1.5 and median['thresholds'][0]['hits'] == 1
        combined = read(match='any', rules=[percentile, {'key': 'return', 'high': -1}])
        assert [(r['unified_code'], r['checks']) for r in combined['rows']] == [('c', [True, False]), ('b', [False, True])]
        assert read(page=2, rules=[percentile])['thresholds'] == median['thresholds']
        tied = read(sort='return', rules=[{'key':'return','mode':'percentile','low':100}])
        assert tied['total'] == 2
        no_data = read(market='SZ', rules=[percentile])
        assert no_data['total'] == 0 and no_data['thresholds'][0]['low'] is None
        flat = read(date='2026-10-21')
        assert flat['rows'][0]['f_clv'] is None and flat['rows'][0]['f_range'] == 0
        assert read(date='2026-10-21', rules=[{'key': 'clv', 'low': -1}])['total'] == 0
        assert read(match='any', rules=[{'key': 'volume', 'high': 1}, {'key': 'return', 'high': -1}])['total'] == 2
        conn.execute(text("INSERT INTO yuanhang_daily_price VALUES ('a','2026-10-21',1,1,2,2500,1,1),"
                          "('a','2026-10-23',10,11,2,100,11,10),('c','2026-10-23',10,9,2,100,11,9)"))
        factor = dict(key='u_123456789abc', name='量比', unit='倍', formula='V / VMA(N)', period=1)
        actual = read(custom=[factor], sort=factor['key'], date='2026-10-22', outcome=True,
                      rules=[{'key': factor['key'], 'low': 4, 'high': 4}])
        assert actual['rows'][0]['unified_code'] == 'a' and actual['total'] == 1
        assert actual['outcome'] == dict(date='2026-10-23', valid=1, baseline_valid=2, average=10, baseline=0, positive=100)
        from empire.features.market_review.chart import chart
        day = '2026-10-22'
        path = chart(conn, 'a', day, factor['key'], [factor])['rows']
        assert path[-1]['day'] == day and path[-1]['value'] == actual['rows'][0]['f_' + factor['key']] == 4
        assert path[0]['value'] is None
        for formula, expected in [('CREF(N)', 1), ('HMAX(N)', 1), ('AMA(N)', 2)]:
            spec = {**factor, 'formula': formula}
            assert chart(conn, 'a', day, spec['key'], [spec])['rows'][-1]['value'] == expected
            assert read(custom=[spec], date=day)['rows'][0]['f_' + spec['key']] is None  # c lacks prior quote
        assert chart(conn, 'missing', day, factor['key'], [factor])['rows'][-1]['value'] is None
        conn.execute(text("UPDATE yuanhang_daily_price SET unified_code='000001.SZ' WHERE unified_code='a'"))
        subset = read(market='SZ', date=day, outcome=True)
        assert subset['sample'] == subset['total'] == subset['outcome']['baseline_valid'] == 1
        with pytest.raises(ValueError, match='公式'):
            read(custom=[{**factor, 'formula': 'unknown(O)'}])
        assert read(page=2)['rows'] == []
        assert read(date='2026-10-21')['rows'][0]['name'] is None


@pytest.mark.parametrize('params', [{'date': '2026-02-30'}, {'page': 0}, {'sort': 'other'},
                                    {'rules': [{'key':'clv','mode':'percentile','low':-1}]},
                                    {'rules': [{'key':'clv','mode':'percentile','high':101}]},
                                    {'rules': [{'key': 'bad', 'low': 1}]}, {'rules': [{'key': 'return', 'low': float('nan')}]},
                                    {'rules': [{'key': 'clv', 'low': 1, 'high': -1}]}])
def test_screen_rejects_invalid_conditions(params):
    with pytest.raises(ValidationError):
        StockScreen(**params)


def test_local_formulas_share_validated_sql_inputs():
    from empire.features.market_review.factor_formula import compile_formula
    from empire.features.market_review.screener import FACTORS

    for factor in FACTORS:
        assert compile_formula(factor['formula'], factor['period']).sql
    volume = compile_formula('V / 10000', 5)
    assert not volume.parameterized and 'NULLIF' in volume.sql
    custom = compile_formula('-(A / AMA(N)) + V / VMA(N)', 10)
    assert custom.parameterized and custom.windows == {('amount_yuan', 10), ('volume_shares', 10)}
    for source in ('N + 1', 'O / (C / H)', '+C', '1e-7'):
        assert compile_formula(source, 5).sql
    for source in ('C ** 2', 'CLOSE', 'CREF(0)', 'A[0]', 'VMA(N, N)', '1e999'):
        with pytest.raises(ValueError, match='公式'):
            compile_formula(source, 5)


def test_external_indicator_operations_retired():
    from empire.desktop_bridge.schemas import READS, WRITES

    assert {'stocks.clients', 'stocks.indicator_status', 'stocks.publish'}.isdisjoint(READS | WRITES)


def test_new_factors_match_chart_and_respect_source_dates_and_missing_values():
    from datetime import date, timedelta

    from empire.desktop_bridge.schemas import FactorChart, FactorResearch
    from empire.features.market_review.chart import chart
    from empire.features.market_review.factor_research import research

    start = date(2026, 1, 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(26)]
    signal, prior = dates[22], dates[20]  # The intervening civil day is closed.
    code = '000001.SZ'
    with create_engine('sqlite://').begin() as conn:
        create_factor_sources(conn)
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INT)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT, name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT, trade_date TEXT, '
                             'open REAL, high REAL, low REAL, close REAL, volume_shares REAL, amount_yuan REAL)')
        for i, day in enumerate(dates):
            trading = i != 21
            conn.execute(text('INSERT INTO trade_calendar VALUES (:day,:trading)'), dict(day=day, trading=trading))
            if not trading:
                continue
            for j in range(1, 7):
                ticker = f'{j:06d}.SZ'
                opening = 11 if day == signal else 10
                close = 12 if day == signal else 10
                conn.execute(text('INSERT INTO yuanhang_daily_price VALUES (:code,:day,:o,12,9,:c,200,2200)'),
                             dict(code=ticker, day=day, o=opening, c=close))
                conn.execute(text('INSERT INTO margin_daily VALUES (:code,:day,:buy,100,:sell,200)'),
                             dict(code=ticker, day=day, buy=80 if day == signal else j, sell=0 if j == 1 else j))
        conn.execute(text('INSERT INTO yuanhang_capital VALUES (:code,:kind,:day,:shares)'), [
            dict(code=code, kind=kind, day=d, shares=s) for kind, d, s in [
                ('total', prior, 1e8), ('total', dates[23], 2e8),
                ('circulating', prior, 5000), ('circulating', signal, 1000), ('circulating', dates[23], None)]])

        def cross(day):
            return screen(conn, **StockScreen(date=day, sort='float_turnover').model_dump())

        expected = dict(opening_gap=10, vwap_deviation=100 / 11, ma_deviation=20, mean_range=30,
                        market_cap=12, float_turnover=20, financing_share=1, lending_share=0)
        snapshot = cross(signal)
        row = next(r for r in snapshot['rows'] if r['unified_code'] == code)
        for key, value in expected.items():
            assert row['f_' + key] == pytest.approx(value)
            history = chart(conn, **FactorChart(date=signal, code=code, key=key).model_dump())['rows']
            assert history[-1]['value'] == pytest.approx(value)
            report = research(conn, **FactorResearch(date_end=dates[-1], count=20, key=key).model_dump())
            assert report['holdout']['valid'] > 0 and report['factor']['key'] == key
        next_row = next(r for r in cross(dates[23])['rows'] if r['unified_code'] == code)
        assert next_row['f_float_turnover'] is None and next_row['f_market_cap'] == 20
        conn.execute(text('DELETE FROM margin_daily WHERE trade_date=:prior'), dict(prior=prior))
        conn.execute(text('UPDATE yuanhang_daily_price SET high=1 WHERE trade_date=:prior'), dict(prior=prior))
        conn.execute(text('UPDATE yuanhang_daily_price SET volume_shares=0 WHERE trade_date=:signal'), dict(signal=signal))
        missing = cross(signal)['rows'][0]
        for key in ('financing_share', 'lending_share', 'mean_range', 'vwap_deviation'):
            assert missing['f_' + key] is None
            assert chart(conn, code, signal, key, [])['rows'][-1]['value'] is None


def test_histogram_covers_full_market_before_filter_and_pagination():
    from empire.features.market_review.screener import thresholds

    key = 'f_amount'
    values = [*range(101), None]
    rows = [{key: value} for value in values]
    _, dist = thresholds(rows, 'amount', [dict(key='amount', low=100)], show_histogram=True)
    assert dist['histogram']['edges'] == list(range(10, 91, 10))
    assert dist['histogram']['counts'] == [10, 10, 10, 10, 10, 10, 10, 10, 11, 10]
    assert sum(dist['histogram']['counts']) == 101
    # At a collapsed central interval, retain both tails and all ties in the middle.
    _, flat = thresholds([{key: v} for v in [-3, *([0]*20), 4]], 'amount', [], show_histogram=True)
    assert flat['histogram'] == {'edges': [0], 'counts': [1, 20, 1]}
    assert thresholds([{key: None}], 'amount', [], show_histogram=True)[1]['histogram'] == {'edges': [], 'counts': []}
    assert 'histogram' not in thresholds(rows, 'amount', [])[1]


def test_coverage_and_price_quality_are_consistent_across_screens_and_charts():
    from empire.features.market_review.breadth import breadth_series
    from empire.features.market_review.chart import chart

    with create_engine('sqlite://').begin() as conn:
        create_factor_sources(conn)
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INT)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT, name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT, trade_date TEXT, '
                             'open REAL, high REAL, low REAL, close REAL, volume_shares REAL, amount_yuan REAL)')
        days = [f'2026-01-{i:02}' for i in range(1, 22)]
        conn.exec_driver_sql('INSERT INTO trade_calendar VALUES (?,1)', [(d,) for d in days])
        conn.exec_driver_sql("INSERT INTO yuanhang_daily_price VALUES ('A.SZ',?,10,11,9,10,200,2400)",
                             [(d,) for d in days])
        conn.exec_driver_sql("UPDATE yuanhang_daily_price SET close=12 WHERE trade_date=?", (days[-2],))
        conn.exec_driver_sql("INSERT INTO yuanhang_daily_price VALUES ('B.SZ',?,10,11,9,10,200,1000),"
                             "('C.SZ',?,10,11,9,10,200,1000),('D.SH',?,10,11,9,10,200,1000)",
                             (days[-3], days[-2], days[-3]))

        def read(day, **kwargs):
            return screen(conn, **StockScreen(date=day, market='SZ', requested_only=True, **kwargs).model_dump())

        bad = read(days[-2], rules=[dict(key='clv', low=-1)], sort='amount')
        assert bad['coverage'] == dict(previous=days[-3], reference=2, retained=1, extra=1, invalid=1, percent=50)
        assert [row['unified_code'] for row in bad['rows']] == ['C.SZ']
        raw = read(days[-2])['rows'][0]
        assert raw['invalid_price'] and raw['close'] == 12 and raw['f_amount'] == 0.24
        assert 'f_market_cap' not in raw and 'f_clv' not in raw
        assert read(days[0])['coverage']['percent'] is None
        assert read(days[-3], outcome=True)['outcome']['valid'] == 0
        assert read(days[-3], outcome=True, return_window='open_to_open')['outcome']['valid'] == 0
        assert breadth_series(conn, days)[days[-1]]['valid'] == 0
        for key in ('opening_gap', 'ma_deviation', 'breakout', 'mean_range'):
            assert read(days[-1], sort=key)['rows'][0]['f_' + key] is None
            points = chart(conn, 'A.SZ', days[-1], key, [])['rows']
            assert points[-2]['invalid_price'] and points[-1]['value'] is None


async def test_paged_screen_reuses_pinned_ranking_until_refresh_archive_or_expiry(monkeypatch):
    from types import SimpleNamespace

    from empire.features.market_review import query
    from empire.plugins.infra.mysql_store import MySQLPlugin

    service = query.ReviewQuery()
    service.mysql = MySQLPlugin({})
    now = [100]
    monkeypatch.setattr(query, 'monotonic', lambda: now[0])
    service.mysql.archive_engine = create_engine('sqlite://')
    with service.mysql.archive_engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INT)')
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT, name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT, trade_date TEXT, '
                             'open REAL, high REAL, low REAL, close REAL, amount_yuan REAL)')
        conn.exec_driver_sql("INSERT INTO yuanhang_daily_price VALUES (?, '2026-01-01',10,11,9,10,?)",
                             [(str(i), i * 10000) for i in range(110)])
        calls = []

        async def snapshot(reader):
            calls.append(1)
            return reader(conn)

        monkeypatch.setattr(service, '_snapshot', snapshot)
        params = StockScreen(requested_only=True, rules=[dict(key='amount', mode='percentile', low=50)]).model_dump()
        first = await service.screen(**params)
        params.update(page=2, date=first['date'])
        second = await service.screen(**params)
        assert len(calls) == 1 and second['total'] == first['total'] == 55
        assert [r['unified_code'] for r in second['rows']] == ['59', '58', '57', '56', '55']
        assert first['thresholds'] == second['thresholds']
        def commit(dataset, count):
            service.mysql._archive([dict(envelope=SimpleNamespace(dataset=dataset), normalized=None,
                                         writer=lambda *args: {'written_count': count})])

        params.update(ranking_id=first['ranking_id'])
        commit('news.flash.page', 1)
        commit('yuanhang.price.year', 0)
        commit('margin.tdx_security', 1)
        assert await service.screen(**params) == second
        assert len(calls) == 1
        commit('yuanhang.price.year', 1)
        await service.screen(**params)
        now[0] += 31
        await service.screen(**params)
        await service.screen(**{**params, 'page': 1, 'ranking_id': None})
        await service.screen(**{**params, 'descending': False})
        assert len(calls) == 5
        await service.stop()
        assert service._ranking is None


async def test_ranking_rejects_same_size_reshuffle_and_changed_outcome_denominator(monkeypatch):
    from empire.features.market_review.query import ReviewQuery
    from empire.plugins.infra.mysql_store import MySQLPlugin

    service = ReviewQuery()
    service.mysql = MySQLPlugin({})
    with create_engine('sqlite://').begin() as conn:
        conn.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT, is_trade INT)')
        conn.exec_driver_sql("INSERT INTO trade_calendar VALUES ('2026-01-05',1),('2026-01-06',1)")
        conn.exec_driver_sql('CREATE TABLE stock(unified_code TEXT, name TEXT)')
        conn.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT, trade_date TEXT, '
                             'open REAL, high REAL, low REAL, close REAL, amount_yuan REAL, volume_shares INT)')
        conn.exec_driver_sql('INSERT INTO yuanhang_daily_price VALUES (?, ?,10,11,9,10,?,100)',
                             [(str(i), day, i * 10000) for i in range(60) for day in ('2026-01-05', '2026-01-06')])

        async def snapshot(reader):
            return reader(conn)

        monkeypatch.setattr(service, '_snapshot', snapshot)
        params = StockScreen(requested_only=True, date='2026-01-05').model_dump()
        first = await service.screen(**params)
        params.update(ranking_id=first['ranking_id'])
        assert (await service.screen(**{**params, 'page': 2}))['rows'][0]['unified_code'] == '9'
        conn.exec_driver_sql("UPDATE yuanhang_daily_price SET amount_yuan=900000 WHERE unified_code='0'")
        service.mysql.archive_revisions = {'yuanhang_daily_price': 1}
        assert await service.screen(**{**params, 'page': 2}) == {'ranking_changed': True}
        params.update(rules=[dict(key='amount', low=59)], ranking_id=None)
        old = await service.screen(**params)
        assert old['total'] == 2
        params.update(ranking_id=old['ranking_id'], outcome=True)
        assert (await service.screen(**params))['outcome']['valid'] == 2
        conn.exec_driver_sql("UPDATE yuanhang_daily_price SET amount_yuan=900000 WHERE unified_code='1'")
        service.mysql.archive_revisions = {'yuanhang_daily_price': 2}
        assert await service.screen(**params) == {'ranking_changed': True}
        fresh = await service.screen(**{**params, 'ranking_id': None})
        assert fresh['total'] == fresh['outcome']['valid'] == 3
