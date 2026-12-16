"""冻结信号后的滚动近邻。只有次日结算完的样本才进历史。"""
from collections import deque
from math import log2
from statistics import fmean

from . import paths
from .replay import PATH_CLOCKS, SIGNAL

LOOKBACK = 40
WARMUP = 20
LONG = 60
LAST = PATH_CLOCKS.index(SIGNAL - 1200)
PRIOR = PATH_CLOCKS.index(SIGNAL - 2400)
FILTERS = ('trend', 'dry', 'rise', 'flat', 'fall', 'below')
VARIANTS = ('wide30', 'wide40', 'open25', 'open35')
MODELS = ('breadth', 'net', 'hit', 'timed', *FILTERS, *VARIANTS)


def factors(row, prior, prices, actions):
    code, daily = row['code'], row['daily']
    keys = [(day, code) for day in prior]
    if len(keys) != LONG or prior != sorted(set(prior)):
        raise ValueError('长期均线需要连续 60 个历史交易日')
    trend = None
    if all(k in prices and k not in actions for k in keys):
        closes = [prices[k][3] for k in keys]
        trend = daily['trend'] and sum(closes[-20:]) * 3 > sum(closes)
    counts = [bar[4] for bar in daily['bars']]
    dry = 15 * sum(counts[-5:]) <= 4 * sum(counts[:-5]) and daily['volume']
    volume = row['volumes']
    expanding = volume[-1] - volume[LAST] > volume[LAST] - volume[PRIOR]
    start = row['prices'][LAST]
    change = (row['price_fen'] - start) * 100
    return dict(trend=trend, dry=dry, rise=change >= start and expanding,
                flat=abs(change) < start and not expanding, fall=change <= -start,
                below=not daily['breakout'])


def vector(row, breadth):
    daily = row['daily']
    return (*paths.vectors(row)[1], daily['gain5'] / .05,
            (row['reference_fen'] / daily['high20'] - 1) / .1,
            log2(daily['recent_volume']), breadth / .2)


def fixed_return(row, budget):
    if not row['accepted']:
        return 0.0
    return paths.slot_return(row, budget)


class Library:
    def __init__(self, budget):
        self.budget = budget
        self.history = deque(maxlen=LOOKBACK)
        self.hits = {}

    def reveal(self, sample, today):
        day = sample['date']
        if sample['due'] != today or not day < today or (self.history and self.history[-1][1] != day):
            raise ValueError('近邻只能使用已经配对至今日早盘的历史样本')
        if len(self.history) == LOOKBACK:
            old, _, group = self.history[0]
            for example in group['7+']:
                del self.hits[old, example.code]
        examples = []
        for row in sample['records']:
            if 'factors' not in row or not sample['market']['known']:
                continue
            v = vector(row, sample['market']['breadth'])
            examples.append(paths.Example(day, row['code'], (v,), fixed_return(row, self.budget)))
            self.hits[day, row['code']] = row['hit']
        self.history.append((day, today, {'7+': examples}))

    def predict(self, day, row, breadth):
        if self.history and self.history[-1][1] != day:
            raise ValueError('近邻窗口终点不等于当前信号日')
        if len(self.history) < WARMUP:
            return None
        groups = [group for _, _, group in self.history]
        nearest = paths.nearest_examples(row, groups, 0, vector=vector(row, breadth))
        if len(nearest) < paths.NEIGHBORS:
            return None
        matches = [dict(date=e.date, code=e.code, distance=distance, net=e.net, hit=self.hits[e.date, e.code])
                   for distance, e in nearest]
        scores = {}
        for key in ('net', 'hit'):
            values = [m[key] for m in matches]
            scores[key] = fmean(values) if None not in values else None
        return dict(matches=matches, **scores)


def pick(rows, key):
    eligible = [r for r in rows if r['prediction'] and r['prediction'][key] is not None]
    if key == 'net':
        eligible = [r for r in eligible if r['prediction'][key] > 0]
    return sorted(eligible, key=lambda r: (-r['prediction'][key], -r['gain'], r['code']))[:1]


def freeze(sample, library, prior, prices, actions):
    day, state = sample['date'], sample['market']
    if prior[-1] >= day:
        raise ValueError('均线只能使用信号日前日 K')
    rows = [r for r in sample['records'] if r['daily'] and r['price_fen'] < r['upper_fen']
            and r['price_fen'] * 100 >= 107 * r['reference_fen']]
    rows.sort(key=lambda r: (-r['gain'], r['code']))
    strong = [r for r in rows if r['daily']['morning']]
    for row in strong:
        row['factors'] = factors(row, prior, prices, actions)
        row['prediction'] = library.predict(day, row, state['breadth']) if state['known'] else None
    active = state['active']
    candidates = strong if active else []
    leader = candidates[:1]
    raw = dict(breadth=leader, net=pick(candidates, 'net'), hit=pick(candidates, 'hit'))
    raw['timed'] = leader if raw['net'] else []
    for key in FILTERS:
        raw[key] = leader if leader and leader[0]['factors'][key] else []
    for cutoff in (30, 40):
        passed = state['known'] >= 100 and state['rising'] * 100 >= cutoff * state['known']
        raw[f'wide{cutoff}'] = strong[:1] if passed else []
    for cutoff in (25, 35):
        options = [r for r in rows if r['prices'][0] * 1000 >= (1000 + cutoff) * r['reference_fen']]
        raw[f'open{cutoff}'] = options[:1] if active else []
    return {name: [{k: r[k] for k in ('code', 'price_fen', 'gain')} for r in items]
            for name, items in raw.items()}
