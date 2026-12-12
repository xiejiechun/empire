"""Retrospective warm episodes of the CPC Oceanic Niño Index and aligned A-share closes."""
import calendar
import json
from datetime import date
from pathlib import Path

from sqlalchemy import bindparam, text

from .theme_reference import LINES


def episodes(series):
    events, run = [], []
    for month, value in series:
        # The historical CPC table displays tenths. Round decimal halves upward
        # on the warm side, retaining the original hundredths for the chart.
        if (value + 5) // 10 >= 5:
            run.append((month, value))
        else:
            if len(run) >= 5:
                events.append((run, False))
            run = []
    if len(run) >= 5:
        events.append((run, True))
    month_index = {month: i for i, (month, _) in enumerate(series)}
    result = []
    for points, ongoing in events:
        last_month = points[-1][0]
        after = month_index[last_month] + 1
        following = [dict(month=m, value=v/100) for m, v in series[after:after+3]]
        result.append(dict(start=points[0][0], last=last_month, open=ongoing,
                           months=[m for m, _ in points], peak=max(v for _, v in points)/100,
                           values=[v/100 for _, v in points], following=following))
    return result


def inventory():
    raw = json.loads(Path(__file__).with_name('oni_reference.json').read_text('utf-8'))
    series = [(f'{year}-{m:02d}', v) for year, values in raw['hundredths_by_center_year'].items()
              for m, v in enumerate(values, 1)]
    return dict(source=raw['source'], retrieved=raw['retrieved'], first=series[0][0],
                through=series[-1][0], seasons=len(series), events=episodes(series))


def read_comparison(conn):
    catalog = inventory()
    events = catalog['events']
    months = {month for event in events for month in event['months']}
    first, last, covered = {}, {}, {}
    for d, trading in conn.execute(text('SELECT trade_date,is_trade FROM trade_calendar '
                               'WHERE trade_date>=:first AND trade_date<:last ORDER BY trade_date'),
                          dict(first=date(1950,1,1), last=next_month(catalog['through']))):
        month = str(d)[:7]
        if month not in months:
            continue
        covered[month] = covered.get(month, 0) + 1
        if trading:
            first.setdefault(month, d)
            last[month] = d
    for month in list(first):
        if covered[month] != calendar.monthrange(*map(int, month.split('-')))[1]:
            first.pop(month)
            last.pop(month)
    stocks = {code: group for group, _, members in LINES for code, _ in members}
    names = dict(conn.execute(text('SELECT unified_code,name FROM stock WHERE unified_code IN :codes')
                              .bindparams(bindparam('codes', expanding=True)), {'codes': sorted(stocks)}).all())
    endpoints = sorted({first[e["start"]] for e in events if e["start"] in first} | set(last.values()))
    query = text('SELECT unified_code,trade_date,close FROM yuanhang_daily_price '
                 'WHERE unified_code IN :codes AND trade_date IN :days').bindparams(
                     bindparam('codes', expanding=True), bindparam('days', expanding=True))
    quotes = {(s,d):v for s,d,v in conn.execute(query, dict(codes=sorted(stocks), days=endpoints))}
    for event in events:
        start = first.get(event['start'])
        event['first_session'] = start
        event['windows'] = []
        for month in event['months']:
            end = last.get(month)
            returns = {code: round(float((quotes[code,end]/quotes[code,start]-1)*100), 2)
                       for code in stocks if (code,start) in quotes and (code,end) in quotes}
            event['windows'].append(dict(last_session=end, returns=returns))
    return dict(catalog, stocks=[dict(code=s, name=names.get(s,s), group=g) for s,g in stocks.items()])


def next_month(month):
    year, number = map(int, month.split('-'))
    return date(year + (number == 12), number % 12 + 1, 1)


async def read_episodes(context):
    mysql = context.get('mysql.store')

    def read():
        with mysql.read_engine.connect() as conn:
            return read_comparison(conn)
    return await mysql.read(read)
