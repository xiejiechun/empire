"""Archived candles and rule-based derivatives dates on the A-share calendar."""
from collections import deque
from datetime import date, datetime, timedelta
from statistics import fmean, pstdev

from sqlalchemy import text

from empire.core.time import CHINA

# First contract months, scoped to the corresponding mainland index family.
FAMILIES = {
    '1B0300': ('IF', '2010-05', 'IO', '2020-01', '2020-01'),
    '1B0016': ('IH', '2015-05', 'HO', '2023-01', '2015-03'),
    '1B0852': ('IM', '2022-08', 'MO', '2022-08', None),
    '1B0905': ('IC', '2015-05', None, None, '2022-10'),
}
DAY = timedelta(days=1)


def month_start(day, offset):
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, 1)


def expiry(calendar, first, weekday, week):
    candidate = first + DAY * ((weekday - first.weekday()) % 7 + 7 * (week - 1))
    while calendar.get(candidate) is False:
        candidate += DAY
    return candidate if calendar.get(candidate) is True else None


def assemble(code, first, end, calendar, prices):
    future, since, option, option_since, etf_since = FAMILIES[code]
    events = {}
    cursor = month_start(first, -1)
    while cursor <= end:
        month = cursor.isoformat()[:7]
        for weekday, week, start, label in (
            (4, 3, since, f'{future} 期货交割'),
            (4, 3, option_since, f'{option} 股指期权到期'),
            (2, 4, etf_since, 'ETF期权到期'),
        ):
            if start and month >= start:
                day = expiry(calendar, cursor, weekday, week)
                if day:
                    events.setdefault(day, []).append(label)
        cursor = month_start(cursor, 1)
    window = deque(maxlen=20)
    rows = []
    day = month_start(first, -2)
    while day <= end:
        state = calendar.get(day)
        price = prices.get(day.isoformat(), {})
        if state is not False:
            valid = price.get('price_relation_valid') and all(
                price.get(k) is not None and price[k] > 0 for k in ('open', 'high', 'low', 'close'))
            if state and valid:
                window.append(float(price['close']))
            else:
                window.clear()
            if day >= first and (state or price):
                row = {k: price[k] if valid else None for k in ('open', 'high', 'low', 'close')}
                mean = fmean(window) if len(window) == 20 else None
                spread = 2 * pstdev(window) if mean is not None else None
                volume = price.get('volume')
                rows.append(dict(day=day.isoformat(), **row, volume=volume if volume is not None and volume >= 0 else None,
                                 ma=mean, upper=mean + spread if spread is not None else None,
                                 lower=mean - spread if spread is not None else None, events=events.get(day, [])))
        day += DAY
    return rows


def buyout_events(engine, first, end):
    # Each date predicate uses the corresponding tender index. A tranche can appear twice.
    query = text("""
        SELECT operation_on AS day, 'operation' AS kind, notice_id, amount_yi, term_days
        FROM pbc_buyout_tender WHERE operation_on BETWEEN :first AND :end
        UNION ALL
        SELECT nominal_due_on AS day, 'maturity' AS kind, notice_id, amount_yi, term_days
        FROM pbc_buyout_tender WHERE nominal_due_on BETWEEN :first AND :end
        ORDER BY day, kind, notice_id, term_days
    """)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(query, dict(first=first, end=end)).mappings()]


async def read_events(registry, index, start, end):
    first, end = date.fromisoformat(start), date.fromisoformat(end)
    if end < first:
        raise ValueError('结束日期不能早于开始日期')
    begin = month_start(first, -2)
    calendar = {}
    cursor = begin
    while cursor <= end:
        result = await registry.get('calendar.query').month(cursor.isoformat()[:7])
        calendar.update((date.fromisoformat(r['trade_date']), r['is_trade']) for r in result['rows']
                        if r['trade_date'] <= end.isoformat())
        cursor = month_start(cursor, 1)
    upper = min(end, datetime.now(CHINA).date())
    prices = {}
    if begin <= upper:
        result = await registry.get('index.prices.query').chart_series(
            code=index, start=begin.isoformat(), end=upper.isoformat())
        prices = {str(r['trade_date']): r for r in result['rows']}
    mysql = registry.get('mysql.store')
    buyouts = await mysql.read(buyout_events, mysql.read_engine, first, end)
    macro = await registry.get("fx678_calendar.query").chart(first,end)
    return dict(macro=macro, buyouts=buyouts, rows=assemble(index, first, end, calendar, prices),
                calendar_gaps=(end - begin).days + 1 - len(calendar))
