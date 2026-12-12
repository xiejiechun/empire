"""Daily cross-sectional research using the screener's point-in-time formula contract."""
from datetime import date, timedelta
from decimal import Decimal
from statistics import mean

from .breadth import breadth_series
from .factor_formula import compile_formula
from .forward_prices import observation_window
from .screener import FACTORS, quantile, sessions
from .study_quotes import signal_rows


def segment(days):
    return dict(start=days[0] if days else None, end=days[-1] if days else None,
                days=len(days), spreads=[], sample=0, valid=0, grouped_days=0,
                groups=[dict(selected=0, observed=0, means=[]) for _ in range(5)])


def accumulate(part, rows):
    part['sample'] += len(rows)
    usable = sorted(((Decimal(str(v)), r) for v, r in rows if v is not None), key=lambda pair: pair[0])
    part['valid'] += len(usable)
    if len(usable) < 5:
        return
    values = [value for value, _ in usable]
    cuts = [quantile(values, p) for p in (20, 40, 60, 80)]
    if cuts[0] == cuts[-1]:
        return
    part['grouped_days'] += 1
    returns = [[] for _ in range(5)]
    for value, outcome in usable:
        group = (0 if value <= cuts[0] else 4 if value >= cuts[3] else
                 1 if value <= cuts[1] else 2 if value <= cuts[2] else 3)
        part['groups'][group]['selected'] += 1
        if outcome is not None:
            returns[group].append(float(outcome))
    if returns[0] and returns[4]:
        part['spreads'].append(mean(returns[4]) - mean(returns[0]))
    for group, daily in zip(part['groups'], returns, strict=True):
        group['observed'] += len(daily)
        if daily:
            group['means'].append(mean(daily))


def research(conn, date_end, count, key, custom, market, stopped=lambda: False, return_window='intraday'):
    matches = [f for f in (*FACTORS, *custom) if f['key'] == key]
    if len(matches) != 1:
        raise ValueError('因子定义缺失或重复')
    factor = matches[0]
    formula = compile_formula(factor['formula'], factor['period'])
    # sessions also checks intervening civil dates for gaps.
    anchor = date.fromisoformat(date_end) + timedelta(days=1)
    lookback = formula.lookback
    window = observation_window(return_window, security='q.unified_code', exit_date='d.exit_day')
    steps = window[0]
    # Training outcomes must be observable by the first holdout signal close.
    gap = steps - 1
    required = count + steps + gap
    calendar = list(reversed(sessions(conn, anchor.isoformat(), required + max(lookback, 19))))
    if len(calendar) < required:
        raise ValueError('截至该日的连续交易日历不足，请缩短区间或补齐日历')
    first = len(calendar) - required
    signals = calendar[first:-steps]
    split = count * 2 // 3
    train_days, holdout_days = signals[:split], signals[split + gap:]
    train, holdout = segment(train_days), segment(holdout_days)
    breadth = breadth_series(conn, calendar[max(0, first-19):-steps], stopped)
    regimes = {state: {period: segment([d for d in days if breadth[d]['state'] == state])
                       for period, days in [('train', train_days), ('holdout', holdout_days)]}
               for state in ('broad', 'narrow')}
    dates = [(i, calendar[i+1], calendar[i+steps]) for i in range(first, first + len(signals))
             if not gap or i != first + split]
    for day, rows in signal_rows(conn, calendar, dates, [formula], market, window, stopped):
        early = day < signals[split]
        accumulate(train if early else holdout, rows)
        state = breadth[day]['state']
        if state in regimes:
            accumulate(regimes[state]['train' if early else 'holdout'], rows)
    for part in [train, holdout, *(part for pair in regimes.values() for part in pair.values())]:
        spreads = part.pop('spreads')
        part.update(paired_days=len(spreads), spread=mean(spreads) if spreads else None)
        for group in part['groups']:
            means = group.pop('means')
            group.update(days=len(means), average=mean(means) if means else None)
    return dict(method=3, return_window=return_window, gap_day=signals[split] if gap else None, regimes=regimes,
                unknown_days=sum(breadth[d]['state'] == 'unknown' for d in train_days + holdout_days),
                date_end=date_end, market=market, count=count,
                factor=factor, train=train, holdout=holdout)
