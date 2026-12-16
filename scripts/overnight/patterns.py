"""Match 14:50 paths only against outcomes observable by that morning."""
from collections import deque
from math import dist, sqrt
from statistics import fmean

from .portfolio import clock
from .replay import PATH_CLOCKS
from .signals import cross_section, rank

LOOKBACK = 5
NEIGHBORS = 3
BASES = ('reference', 'open')
PATTERN_METHODS = (*BASES, 'composite', 'liquidity')
ROOT_N = sqrt(len(PATH_CLOCKS))


def curve(prices, reference):
    """Percentage points from the path day's own ex-rights reference price."""
    values = tuple(100 * (p - reference) / reference for p in prices)
    mean = fmean(values)
    sigma = sqrt(fmean((v - mean) ** 2 for v in values))
    shape = tuple((v - mean) / max(0.5, sigma) for v in values)
    # One unit of shape RMS has the weight of 2 percentage points in level or scale.
    vector = (*shape, ROOT_N * mean / 2, ROOT_N * sigma / 2)
    return tuple(round(v, 4) for v in values), vector


def outcome(market, code, basis):
    tape = market.tapes.get(code)
    base = market.reference(code) if basis == 'reference' else market.open_prices.get(code)
    result = dict(code=code, base_fen=base, hit=None, peak_return=None, mark_return=None)
    if not tape or not base or not tape.peak:
        return result
    hit = tape.peak * 100 >= base * 103
    result.update(peak_fen=tape.peak, peak_time=clock(tape.peak_second),
                  peak_return=tape.peak / base - 1, missing_auction=tape.missing_auction,
                  hit=hit if hit or tape.morning_complete else None)
    if tape.early_mark:
        result['mark_return'] = tape.early_mark / base - 1
    return result


def summarize(observations):
    known = [row for row in observations if row['hit'] is not None]
    hits = sum(row['hit'] for row in known)
    marked = [row['mark_return'] for row in observations if row['mark_return'] is not None]
    return dict(total=len(observations), known=len(known), hits=hits,
                rate=hits / len(known) if known else None, marked=len(marked),
                mean_mark_return=fmean(marked) if marked else None)


def mean_path(paths):
    if not paths:
        return None
    return [round(fmean(values), 4) for values in zip(*paths, strict=True)]


def closest(code, vector, samples):
    best = None
    minimum = float('inf')
    for peer, sample in samples.items():
        if peer == code:
            continue
        distance = dist(vector, sample['vector'])
        if distance < minimum or (distance == minimum and peer < best):
            minimum, best = distance, peer
    if best is not None:
        return minimum / ROOT_N, best


def match(rows, paths, history, count):
    ranked = []
    for row in rows:
        code = row['code']
        peers = []
        for index, day in enumerate(history):
            found = closest(code, paths[code]['vector'], day['samples'])
            if found:
                distance, peer = found
                peers.append((distance, index, peer))
        if len(peers) >= NEIGHBORS:
            nearest = sorted(peers)[:NEIGHBORS]
            ranked.append((fmean(d for d, _, _ in nearest), code, nearest, row))
    picks = []
    for score, code, nearest, row in sorted(ranked, key=lambda item: item[:2])[:count]:
        matches = []
        for distance, index, peer in nearest:
            day = history[index]
            sample = day['samples'][peer]
            matches.append(dict(code=peer, path_date=day['path_date'], label_date=day['label_date'],
                                path_pct=sample['path_pct'], peak_return=sample['peak_return'],
                                distance=distance))
        picks.append(dict(code=code, price_fen=row['price_fen'], path_pct=paths[code]['path_pct'],
                          distance=score, matches=matches))
    return picks


class PatternStudy:
    def __init__(self):
        self.day = None
        self.paths = {}
        self.eligible = {}
        self.history = {basis: deque(maxlen=LOOKBACK) for basis in BASES}
        self.daily = []
        self.validation = []
        self.retrospective = {}

    def observe(self, market, prior_picks=None, *, last=False):
        """Resolve yesterday's list before learning from today's first ten minutes."""
        if self.day is not None and self.day >= market.day:
            raise ValueError('分时学习要求交易日严格递增')
        if self.day is not None:
            record = dict(path_date=self.day, label_date=market.day)
            test = dict(signal_date=self.day, outcome_date=market.day)
            for basis in BASES:
                labels = {code: outcome(market, code, basis) for code in market.tapes}
                hits = [row for row in labels.values() if row['hit']]
                samples = {row['code']: dict(**self.paths[row['code']], peak_return=row['peak_return'])
                           for row in hits if row['code'] in self.paths}
                others = [self.paths[k]['path_pct'] for k, v in labels.items()
                          if v['hit'] is False and k in self.paths]
                record[basis] = dict(**summarize(list(labels.values())), templates=len(samples),
                                     hit_codes=[row['code'] for row in hits],
                                     mean_hit_pct=mean_path([s['path_pct'] for s in samples.values()]),
                                     mean_other_pct=mean_path(others), other_paths=len(others))
                if prior_picks is not None:
                    selected = [outcome(market, row['code'], basis) for row in prior_picks[basis]]
                    pool = [outcome(market, code, basis) for code in self.eligible]
                    test[basis] = dict(selected=selected, stats=summarize(selected), pool=summarize(pool))
                if last:
                    self.retrospective[basis] = self.same_day_examples(samples, market, basis)
                self.history[basis].append(dict(path_date=self.day, label_date=market.day, samples=samples))
            self.daily.append(record)
            if prior_picks is not None:
                self.validation.append(test)
        self.day = market.day
        self.paths = {}
        self.eligible = {}
        for code, tape in market.tapes.items():
            ref = market.reference(code)
            if ref and tape.path:
                values, vector = curve(tape.path, ref)
                self.paths[code] = dict(path_pct=values, vector=vector, price_fen=tape.path[-1])

    def same_day_examples(self, samples, market, basis):
        """Hindsight diagnostic only. The peer's AM outcome is never a search filter."""
        pairs = []
        for code, source in samples.items():
            found = closest(code, source['vector'], self.eligible)
            if not found:
                continue
            distance, peer = found
            pairs.append(dict(source=code, source_peak=source['peak_return'], distance=distance,
                              peer=peer, outcome=outcome(market, peer, basis)))
        for pair in sorted(pairs, key=lambda item: (item['distance'], item['source']))[:5]:
            pair['source_path_pct'] = samples[pair['source']]['path_pct']
            pair['peer_path_pct'] = self.eligible[pair['peer']]['path_pct']
        return dict(path_date=self.day, outcome_date=market.day, pairs=pairs,
                    stats=summarize([p['outcome'] for p in pairs]),
                    unique_peers=len({p['peer'] for p in pairs}))

    def predict(self, market, settings):
        if market.day != self.day or len(self.daily) < LOOKBACK:
            raise ValueError('分时模板日期与信号日不符或学习期不足')
        info, candidates = cross_section(market, settings)
        rows = [row for row in candidates if row['code'] in self.paths]
        self.eligible = {row['code']: self.paths[row['code']] for row in rows}
        originals = rank(rows, info['breadth'], settings.count)
        picks = {name: originals[name] for name in ('composite', 'liquidity')}
        for basis in BASES:
            picks[basis] = match(rows, self.eligible, self.history[basis], settings.count)
        info.update(path_eligible=len(rows), training_dates=[d['path_date'] for d in self.daily[-LOOKBACK:]])
        return info, picks

    def report(self):
        results = {}
        for basis in BASES:
            observed = [v[basis] for v in self.validation]
            selected = [s for v in observed for s in v['selected']]
            known = sum(v['pool']['known'] for v in observed)
            hits = sum(v['pool']['hits'] for v in observed)
            results[basis] = dict(**summarize(selected), pool_known=known, pool_hits=hits,
                                  pool_rate=hits / known if known else None)
        return dict(times=[clock(s) for s in PATH_CLOCKS], daily=self.daily, validation=self.validation,
                    summary=results, last_day_retrospective=self.retrospective)
