"""Read the three comparison windows against the archived trading calendar."""
from datetime import date, datetime, timedelta

from sqlalchemy import text

from empire.core.time import CHINA
from empire.features.calendar.api import read_trade_day_cutoff

WINDOWS = (
    ('2015', '2015-06-03', '2016-01-08'),
    ('2022', '2021-12-13', '2022-09-30'),
    ('2026', '2026-07-01', None),
)


def latest_close(engine, start, now):
    with engine.connect() as conn:
        cutoff, detail = read_trade_day_cutoff(conn, now)
        if cutoff is None:
            return None, detail
        latest = conn.execute(text(
            "SELECT MAX(trade_date) FROM yuanhang_index_daily_price "
            "WHERE index_code='399006' AND trade_date BETWEEN :start AND :cutoff"
        ), {'start': start, 'cutoff': cutoff.date()}).scalar_one()
        if latest is None:
            return None, '本轮尚无已收盘日 K 归档'
        lag = f'最近已收盘交易日为 {cutoff.date()}，行情归档截至 {latest}' if latest < cutoff.date() else ''
        return latest.isoformat(), lag


def calendar_rows(engine, start, end):
    with engine.connect() as conn:
        return dict(conn.execute(text(
            'SELECT trade_date,is_trade FROM trade_calendar '
            'WHERE trade_date BETWEEN :start AND :end'
        ), {'start': start, 'end': end}).all())


def comparison_window(year, start, end, calendar, prices):
    quotes = {str(r['trade_date']): r for r in prices}
    current = date.fromisoformat(start)
    last = date.fromisoformat(end)
    rows, missing = [], []
    while current <= last:
        day = current.isoformat()
        if current not in calendar:
            missing.append(f'{day} 缺交易日历')
        elif calendar[current]:
            quote = quotes.get(day)
            if quote and quote['price_relation_valid'] and quote['close'] is not None and quote['close'] > 0:
                rows.append({'date': day, 'close': float(quote['close'])})
            else:
                missing.append(f'{day} 缺有效收盘价')
        elif day in (start, end):
            missing.append(f'{day} 区间端点未确认为交易日')
        current += timedelta(days=1)
    return {'year': year, 'rows': rows, 'missing': missing}


async def read_cycles(registry):
    store = registry.get('mysql.store')
    prices = registry.get('index.prices.query')
    windows = []
    notice = ''
    for year, start, end in WINDOWS:
        if end is None:
            end, notice = await store.read(latest_close, store.read_engine, start, datetime.now(CHINA))
            if end is None:
                windows.append({'year': year, 'rows': [], 'missing': [notice]})
                continue
        calendar = await store.read(calendar_rows, store.read_engine, start, end)
        result = await prices.chart_series(code='399006', start=start, end=end)
        windows.append(comparison_window(year, start, end, calendar, result['rows']))
    return {'windows': windows, 'notice': notice}
