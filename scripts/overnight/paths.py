"""Match D's as-of price and volume paths to completed overnight trades."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from math import dist, log2, sqrt
from statistics import fmean

from .replay import PATH_CLOCKS

WINDOW = 20
NEIGHBORS = 8
EDGES = (0, 1, 3, 5, 7)
BANDS = ('negative', '0-1', '1-3', '3-5', '5-7', '7+')
PRICE_UNIT = 0.02 * sqrt(len(PATH_CLOCKS))


def band(price, reference):
    return BANDS[bisect_right([reference * (100 + k) for k in EDGES], price * 100)]


def price_volume(market, row):
    code = row['code']
    tape = market.tapes[code]
    ref = market.reference(code)
    return dict(code=code, reference_fen=ref, price_fen=row['price_fen'], high_1450_fen=tape.high_1450,
                band=band(row['price_fen'], ref), gain=(row['price_fen'] - ref) / ref,
                typical_shares=row['typical_shares'], prices=tape.path, volumes=tape.path_volume)


def sample(market, row):
    return dict(**price_volume(market, row), limit_fen=row['limit_fen'], upper_fen=market.limits(row['code'])[1])


def vectors(item):
    prices = tuple((p / item['reference_fen'] - 1) / PRICE_UNIT for p in item['prices'])
    volumes = item['volumes']
    previous = (0, *volumes[:-1])
    fractions = tuple(sqrt((v - u) / volumes[-1]) / 0.3 for u, v in zip(previous, volumes, strict=True))
    size = log2(volumes[-1] / item['typical_shares'])
    return prices, (*prices, *fractions, size)


@dataclass(frozen=True)
class Example:
    date: date
    code: str
    vectors: tuple
    net: float | None


def slot_return(row, budget):
    if row['value_fen'] is None:
        return 0
    return row['net_fen'] / budget if row['net_fen'] is not None else None


def examples(day, records, budget):
    groups = defaultdict(list)
    for row in records:
        value = slot_return(row, budget)
        groups[row['band']].append(Example(day, row['code'], vectors(row), value))
    return dict(groups)


def nearest_examples(item, history, mode, *, vector=None):
    if vector is None:
        vector = vectors(item)[mode]
    closest = []
    for groups in history:
        options = [(dist(vector, past.vectors[mode]), past.code, past)
                   for past in groups.get(item['band'], ()) if past.code != item['code']]
        if options:
            distance, _, example = min(options, key=lambda v: v[:2])
            closest.append((distance, example))
    return sorted(closest, key=lambda v: (v[0], v[1].date, v[1].code))[:NEIGHBORS]


def prediction(item, history, mode):
    nearest = nearest_examples(item, history, mode)
    if len(nearest) < NEIGHBORS or any(e.net is None for _, e in nearest):
        return None
    return dict(score=fmean(e.net for _, e in nearest),
                matches=[dict(date=e.date, code=e.code, distance=d, net=e.net) for d, e in nearest])


def rank(items, history, threshold, active, count):
    rows = []
    for item in items:
        if item['gain'] < min(threshold, 0.01):
            continue
        price = prediction(item, history, 0)
        joint = prediction(item, history, 1)
        if price and joint:
            item.update(price_score=price['score'], joint_score=joint['score'])
            rows.append(dict(code=item['code'], price_fen=item['price_fen'], limit_fen=item['limit_fen'],
                             gain=item['gain'], band=item['band'], price=price, joint=joint))

    def pick(key, floor=threshold, *, positive=False, gated=True):
        if gated and not active:
            return []
        options = []
        for row in rows:
            if row['gain'] < floor:
                continue
            score = row['gain'] if key == 'gain' else row[key]['score']
            if positive and score <= 0:
                continue
            entry = {k: row[k] for k in ('code', 'price_fen', 'limit_fen', 'gain', 'band')}
            entry['score'] = score
            if key != 'gain':
                entry['matches'] = row[key]['matches']
            options.append(entry)
        return sorted(options, key=lambda v: (-v['score'], v['code']))[:count]

    return dict(gain=pick('gain'), price=pick('price'), joint=pick('joint'),
                positive=pick('joint', positive=True), ungated=pick('joint', positive=True, gated=False),
                one=pick('joint', 0.01, positive=True), five=pick('joint', 0.05, positive=True))
