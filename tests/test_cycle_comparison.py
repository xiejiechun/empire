from datetime import date

from empire.features.observation_calendar.cycle_prices import comparison_window


def test_window_reports_unknown_day_missing_close_and_invalid_ohlc():
    days = {date(2026, 11, i): i != 22 for i in (20, 22, 23, 24)}
    prices = [
        dict(trade_date='2026-11-20', close=2000, price_relation_valid=True),
        dict(trade_date='2026-11-24', close=1800, price_relation_valid=False),
    ]
    result = comparison_window('2026', '2026-11-20', '2026-11-24', days, prices)
    assert result['rows'] == [dict(date='2026-11-20', close=2000)]
    assert result['missing'] == ['2026-11-21 缺交易日历', '2026-11-23 缺有效收盘价', '2026-11-24 缺有效收盘价']
def test_running_window_follows_archive_on_each_read(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from empire.features.observation_calendar import cycle_prices

    latest = ['2026-11-27', '2026-12-01']
    requests = []

    async def read(fn, *args):
        if fn is cycle_prices.latest_close:
            return latest.pop(0), ''
        return {}

    async def chart_series(**params):
        requests.append(params['end'])
        return {'rows': []}

    monkeypatch.setattr(cycle_prices, 'WINDOWS', (('2026', '2026-07-01', None),))
    registry = {'mysql.store': SimpleNamespace(read=read, read_engine=None),
                'index.prices.query': SimpleNamespace(chart_series=chart_series)}
    asyncio.run(cycle_prices.read_cycles(registry))
    asyncio.run(cycle_prices.read_cycles(registry))
    assert requests == ['2026-11-27', '2026-12-01']
