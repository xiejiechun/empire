"""Subsequent A-share returns for each historical ONI episode."""
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime
from statistics import median, quantiles

from sqlalchemy import bindparam, text

from empire.core.time import CHINA
from empire.features.adjustment.api import full_forward_history, window_returns
from empire.features.calendar.api import read_trade_day_cutoff

from .enso_episodes import inventory
from .index_events import month_start
from .theme_reference import LINES, observation_codes


def event_window(event, season, months):
    center = date.fromisoformat(event['months'][season-1] + '-01')
    # A centered three-month season includes the month after the center.
    start = month_start(center, 1)
    return start, month_start(start, months)


def month_ends(conn, months):
    first, last = min(months), month_start(max(months), 1)
    records = conn.execute(text('SELECT trade_date,is_trade FROM trade_calendar '
                                'WHERE trade_date>=:first AND trade_date<:last ORDER BY trade_date'),
                           dict(first=first, last=last))
    counts, ends = defaultdict(int), {}
    for day, flag in records:
        day = date.fromisoformat(str(day))
        month = day.replace(day=1)
        if month in months and flag in (0, 1):
            counts[month] += 1
            if flag:
                ends[month] = day
    return {m: day for m, day in ends.items() if counts[m] == monthrange(m.year, m.month)[1]}


def trading_sessions(conn, start, end):
    """Count elapsed sessions only across a complete sequence of calendar days."""
    rows = conn.execute(text('SELECT trade_date,is_trade FROM trade_calendar '
                             'WHERE trade_date BETWEEN :start AND :end ORDER BY trade_date'),
                        dict(start=start, end=end)).all()
    if len(rows) != (end-start).days+1 or any(flag not in (0, 1) for _, flag in rows):
        return None
    return [date.fromisoformat(str(day)) for day, flag in rows if flag]


def rolling_scenarios(conn, code, day, holding):
    """Compare like holding periods without compressing suspensions out of the calendar."""
    if not holding:
        return dict(issue='剩余交易日历不完整')
    start = day.replace(year=day.year-5, day=min(day.day, monthrange(day.year-5, day.month)[1]))
    try:
        history = full_forward_history(conn, code, day, lower=start)
    except ValueError as exc:
        return dict(issue=str(exc))
    if history['anchor'] != day.isoformat():
        return dict(issue='缺少本次收盘价')
    prices = [bar[4] if len(bar) == 5 else None for bar in history['bars']]
    changes = [(end / begin - 1) * 100 for begin, end in zip(prices, prices[holding:]) if begin and end]
    if len(changes) < 252:
        return dict(issue=f'仅有 {len(changes)} 个有效窗口，至少需要 252 个')
    # Every band shares the same population, holding period and adjustment anchor.
    cuts = quantiles(changes, n=20, method='inclusive')
    recent = [p for p in prices[-252:] if p is not None and p > 0]
    return dict(count=len(changes), low=cuts[1], lower_quartile=cuts[4],
                base_low=cuts[7], middle=cuts[9], base_high=cuts[11],
                upper_quartile=cuts[14], high=cuts[17],
                recent_low=min(recent), recent_high=max(recent), recent_count=len(recent))


def remaining_stock(conn, code, periods, windows, current):
    returns = window_returns(conn, code, windows)
    rows = []
    for period in periods:
        interval = period['entry'], period['end']
        value, reason = returns.get(interval, (None, '日历缺失或没有剩余交易日'))
        prior, prior_reason = returns.get((period['anchor'], period['entry']), (None, '缺少对齐日'))
        rows.append(dict(period, value=value, reason=reason, prior=prior, prior_reason=prior_reason))
    values = [r['value'] for r in rows if r['value'] is not None]
    paired = [r['prior'] for r in rows if r['prior'] is not None and r['value'] is not None]
    progress, progress_reason = returns[current]
    return dict(rows=rows, count=len(values), up=sum(v > 0 for v in values),
                progress=progress, progress_reason=progress_reason, paired_count=len(paired),
                prior_median=median(paired) if len(paired) >= 3 else None,
                typical=median(values) if len(values) >= 3 else None, worst=min(values, default=None))


def read_remaining(conn):
    """Align all members to one snapshot so that the shortlist and drilldown agree."""
    catalog = inventory()
    current = next((e for e in catalog['events'] if e['open']), None)
    if not current:
        return dict(issue='本地 ONI 序列没有进行中的事件')
    cutoff, error = read_trade_day_cutoff(conn, datetime.now(CHINA))
    if cutoff is None:
        return dict(issue=error)
    day = conn.scalar(text('SELECT MAX(trade_date) FROM yuanhang_daily_price WHERE trade_date<=:day'),
                      dict(day=cutoff.date()))
    if day is None:
        return dict(issue='缺少已收盘行情')
    day = date.fromisoformat(str(day))
    if day != cutoff.date():
        return dict(issue='等待最新收盘行情')
    season = len(current['months'])
    periods = [(e, *event_window(e, season, 6)) for e in catalog['events'] if len(e['months']) >= season]
    ends = month_ends(conn, {m for _, start, end in periods for m in (start, end)})
    start, target = event_window(current, season, 6)
    anchor, horizon = ends.get(start), ends.get(target)
    result = dict(day=day, season=season, anchor=anchor, horizon=horizon, target_month=target.strftime('%Y-%m'))
    if not anchor or day < anchor:
        return dict(result, issue='行情尚未覆盖本轮起算收盘日')
    if day >= target and not horizon:
        return dict(result, issue='目标月份交易日历不完整')
    if horizon and day >= horizon:
        return dict(result, issue='本轮半年观察期已到期')
    sessions = trading_sessions(conn, anchor, day)
    if not sessions or sessions[-1] != day:
        return dict(result, issue='本轮交易日历不完整')
    offset = len(sessions)-1
    rows, windows = [], {(anchor, day)}
    for event, first, last in periods:
        if event['open'] or first not in ends or last not in ends:
            continue
        finish = ends[last]
        history = trading_sessions(conn, ends[first], finish)
        entry = history[offset] if history and len(history) > offset else None
        row = dict(event=event['start'], anchor=ends[first], entry=entry, end=finish)
        if entry:
            windows.add((ends[first], entry))
        if entry and entry < finish:
            windows.add((entry, finish))
        rows.append(row)
    future = trading_sessions(conn, day, horizon) if horizon else []
    holding = len(future)-1 if future and future[0] == day and future[-1] == horizon else None
    stocks = {}
    for code in sorted(observation_codes()):
        stock = remaining_stock(conn, code, rows, windows, (anchor, day))
        stock['scenarios'] = rolling_scenarios(conn, code, day, holding)
        stocks[code] = stock
    return dict(result, elapsed=offset, holding=holding, stocks=stocks)


def read_stock_cycles(conn, code):
    if code not in observation_codes():
        raise ValueError('请选择图谱内的证券')
    cutoff, problem = read_trade_day_cutoff(conn, datetime.now(CHINA))
    if cutoff is None:
        raise ValueError(problem)
    result = full_forward_history(conn, code, cutoff.date())
    catalog = inventory()
    periods = [(e, *[month_start(date.fromisoformat(e[key]+'-01'), 1) for key in ('start','last')])
               for e in catalog['events']]
    ends = month_ends(conn, {m for _, start, end in periods for m in (start, end)})
    return dict(result, code=code, retrieved=catalog['retrieved'], through=catalog['through'], cycles=[
        dict(start=e['start'], last=e['last'], ongoing=e['open'], peak=e['peak'],
             entry=ends.get(start), exit=ends.get(end)) for e, start, end in periods])


def group_summary(values, benchmark):
    typical = median(values) if len(values) >= 2 else None
    return dict(n=len(values), change=typical, excess=typical-benchmark
                if typical is not None and benchmark is not None else None)


def read_returns(conn, anchor, months):
    catalog = inventory()
    current = next((e for e in catalog['events'] if e['open']), None)
    season = {'onset': 1, 'fifth': 5, 'matched': len(current['months']) if current else 0}[anchor]
    periods = [(event, *event_window(event, season, months)) for event in catalog['events']
               if season and len(event['months']) >= season]
    ends = month_ends(conn, {m for _, start, end in periods for m in (start, end)}) if periods else {}
    cutoff, problem = read_trade_day_cutoff(conn, datetime.now(CHINA))
    if cutoff is None:
        raise ValueError(problem)
    windows = {(ends[s], ends[e]) for _, s, e in periods if s in ends and e in ends and ends[e] <= cutoff.date()}
    days = sorted({day for w in windows for day in w})
    benchmark = {date.fromisoformat(str(day)): close for day, close in conn.execute(text(
        "SELECT trade_date,close FROM yuanhang_index_daily_price "
        "WHERE index_code='1B0300' AND trade_date IN :days").bindparams(bindparam('days', expanding=True)),
        dict(days=days))}
    codes = [code for _, _, members in LINES for code, _ in members]
    names = dict(conn.execute(text('SELECT unified_code,name FROM stock WHERE unified_code IN :codes')
                 .bindparams(bindparam('codes', expanding=True)), dict(codes=codes)).all())
    prices = {code: window_returns(conn, code, windows) for code in codes}
    rows = []
    for event, first, last in periods:
        start, end = ends.get(first), ends.get(last)
        a, b = benchmark.get(start), benchmark.get(end)
        market = float((b/a-1)*100) if a and b and a>0 and b>0 and (start, end) in windows else None
        issue = '尚未走完观察期' if last > cutoff.date() or (end and end > cutoff.date()) else '交易日历缺失'
        returns, groups = {}, []
        for name, _, members in LINES:
            values = []
            for code, _ in members:
                value, reason = prices[code].get((start, end), (None, issue))
                returns[code] = dict(value=value, reason=reason)
                if value is not None:
                    values.append(value)
            groups.append(dict(name=name, **group_summary(values, market)))
        rows.append(dict(start=event['start'], last=event['last'], ongoing=event['open'],
                         anchor_month=first, end_month=last, entry=start, exit=end, benchmark=market,
                         issue=None if (start, end) in windows else issue, groups=groups, stocks=returns))
    summary = []
    for i, (name, _, _) in enumerate(LINES):
        groups = [r['groups'][i] for r in rows if not r['ongoing']]
        changes = [g['change'] for g in groups if g['change'] is not None]
        excesses = [g['excess'] for g in groups if g['excess'] is not None]
        summary.append(dict(name=name, change=median(changes) if changes else None,
                            excess=median(excesses) if excesses else None, count=len(changes),
                            up=sum(v>0 for v in changes), paired=len(excesses), beat=sum(v>0 for v in excesses)))
    return dict(anchor=anchor, months=months, season=season, cutoff=cutoff.date(), retrieved=catalog['retrieved'], rows=rows,
                summary=summary, stocks=[dict(code=code, name=names.get(code) or code, group=group)
                                        for group, _, members in LINES for code, _ in members])
