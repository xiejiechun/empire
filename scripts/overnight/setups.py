"""在早盘强势第一名上检验回调、区间收窄、位置及成交量时段。"""
from . import path_outcomes
from .replay import OPEN, PATH_CLOCKS, SIGNAL

FILTERS = ('rest', 'below', 'reset', 'narrow', 'lower', 'active', 'early', 'afternoon', 'late')
MODELS = ('gain', 'morning', *FILTERS, 'rerank')
FIRST_HALF_HOUR = PATH_CLOCKS.index(OPEN + 1800)
MIDDAY = PATH_CLOCKS.index(11 * 3600 + 1800)
PREVIOUS = PATH_CLOCKS.index(SIGNAL - 2400)
LAST = PATH_CLOCKS.index(SIGNAL - 1200)


def price_range(bars):
    return max(bar[1] for bar in bars), min(bar[2] for bar in bars)


def conditions(row):
    daily = row['daily']
    bars, volumes = daily['bars'], row['volumes']
    if len(bars) != 20 or len(volumes) != len(PATH_CLOCKS) or volumes[-1] <= 0:
        raise ValueError('需要 20 根日 K 和截至 14:50 的完整分时成交量')
    old_high, old_low = price_range(bars[:10])
    high, low = price_range(bars[10:])
    tight = high * old_low < old_high * low and high * 100 <= low * 115
    lower = 2 * bars[-1][3] <= max(old_high, high) + min(old_low, low)
    rest = bars[-1][3] <= bars[-6][3]
    below = not daily['breakout']
    return dict(rest=rest, below=below, reset=rest and below, narrow=tight, lower=lower,
                active=daily['volume'], early=volumes[FIRST_HALF_HOUR] * 3 >= volumes[-1],
                afternoon=(volumes[-1] - volumes[MIDDAY]) * 2 >= volumes[-1],
                late=volumes[-1] - volumes[LAST] > volumes[LAST] - volumes[PREVIOUS])


def select(ranked):
    strong = [r for r in ranked if r['daily']['morning']]
    for row in strong:
        row['setup'] = conditions(row)
    leader = strong[:1]
    groups = dict(gain=ranked[:1], morning=leader)
    for key in FILTERS:
        groups[key] = leader if leader and leader[0]['setup'][key] else []
    groups['rerank'] = [r for r in strong if r['setup']['reset']][:1]
    return {name: [dict(code=r['code'], price_fen=r['price_fen'], gain=r['gain']) for r in group]
            for name, group in groups.items()}


def attribution(samples, signals, account):
    """Keep the original leader's actual fills to distinguish forgone trades from resized ones."""
    candidates = [r for s in samples for r in s['records'] if 'setup' in r]
    results = {}
    for key in FILTERS:
        dates = {s['date'] for s in signals if s['frozen'][key]}
        sides = {}
        for keep, side in ((True, 'kept'), (False, 'skipped')):
            rows = [r for r in candidates if r['setup'][key] == keep]
            trades = [t for t in account['trades'] if t['buy'] and (t['date'] in dates) == keep]
            sold = [t for t in trades if t['status'] == 'sold']
            value = sum(t['buy']['value_fen'] for t in trades)
            profit = sum(t['net_fen'] for t in sold) if len(sold) == len(trades) else None
            sides[side] = dict(candidates=path_outcomes.describe(rows), bought=len(trades), sold=len(sold),
                               wins=sum(t['net_fen'] > 0 for t in sold), value_fen=value, profit_fen=profit,
                               net_per_yuan=profit / value if value and profit is not None else None)
        results[key] = sides
    return results
