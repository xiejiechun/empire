"""14:50 price/volume signals, trained on completed overnight observations."""
from collections import Counter, deque
from math import log
from statistics import fmean, median

from .auction import limit_order, uncross
from .patterns import LOOKBACK, outcome, summarize
from .portfolio import executable, execution, sweep
from .signals import cross_section, percentiles, rank, side_levels

MODELS = ('liquidity', 'composite', 'quiet', 'expansion', 'support', 'pullback',
          'breadth', 'learn_hit', 'learn_net')
FEATURES = ('morning', 'afternoon', 'momentum', 'volatility', 'drawdown', 'premium',
            'volume_ratio', 'up_share', 'pressure', 'spread', 'amount_fen')


def path_features(market, row):
    code = row['code']
    tape = market.tapes[code]
    prices, volumes = tape.path, tape.path_volume
    if not prices or len(prices) != len(volumes) or any(a > b for a, b in zip(volumes, volumes[1:])):
        return None
    _, middle, now = tape.anchors
    pressure = []
    for q in tape.anchors:
        bids, asks = side_levels(q.bids, True), side_levels(q.asks, False)
        if len(bids) != 5 or len(asks) != 5 or bids[0][0] >= asks[0][0]:
            return None
        buy = sum(n for _, n in bids)
        sell = sum(n for _, n in asks)
        pressure.append((buy - sell) / (buy + sell))
    up = sum(volumes[i] - volumes[i - 1] for i in range(len(prices) - 5, len(prices))
             if prices[i] > prices[i - 1])
    total = volumes[-1] - volumes[-6]
    if total <= 0:
        return None
    return dict(morning=prices[23] / market.reference(code) - 1,
                afternoon=now.price / prices[23] - 1,
                volatility=sum((b / a - 1) ** 2 for a, b in zip(prices, prices[1:])) ** 0.5,
                drawdown=now.price / max(prices) - 1, premium=now.price * now.volume / now.amount - 1,
                up_share=up / total, pressure=fmean(pressure),
                spread=(now.asks[0][0] - now.bids[0][0]) / now.price,
                tail_volume=now.volume - middle.volume, volume=now.volume)


def buckets(row):
    return {key: int(row[key + '_rank'] * 5) for key in FEATURES}


def net_label(market, code, order, settings):
    """Only the first 09:35 book, excluding unresolved observations from training."""
    tape = market.tapes.get(code)
    if not order or not tape or not tape.bid_0935 or code in market.actions:
        return None
    q = tape.bid_0935
    levels, _ = executable(market, code, q, True)
    fills = sweep(levels, order['shares'], settings.depth_pct, {})
    if sum(n for _, n in fills) != order['shares']:
        return None
    sale = execution(fills, q, code, market, settings, True)
    return (order['cash_delta_fen'] + sale['cash_delta_fen']) / order['value_fen']


def fit_day(labels):
    known = [(group, value) for group, value in labels if value is not None]
    base = fmean(v for _, v in known) if known else None
    table = {}
    for key in FEATURES:
        totals, counts = [0.0] * 5, [0] * 5
        for group, value in known:
            index = group[key]
            totals[index] += value - base
            counts[index] += 1
        table[key] = [v / (n + 50) for v, n in zip(totals, counts, strict=True)]
    return dict(known=len(known), mean=base, excess=table)


def learned_scores(history, target):
    return {key: [fmean(day[target]['excess'][key][i] for day in history) for i in range(5)]
            for key in FEATURES}


def score(rows, history, breadth, count):
    original = rank(rows, breadth, count)
    weights = {key: learned_scores(history, key) for key in ('learn_net', 'learn_hit')}
    for row in rows:
        row['expansion_size'] = (row['relative_volume'] * row['relative_tail']) ** 0.5
        row['moderate'] = -abs(log(row['expansion_size'] / 1.3))
        row['near_vwap'] = -abs(row['premium'] - 0.003)
    percentiles(rows, ('expansion_size', 'moderate', 'near_vwap', 'relative_tail'))
    for row in rows:
        group = buckets(row)
        for key, values in weights.items():
            row[key] = fmean(values[k][i] for k, i in group.items())
        row['quiet'] = 1 - row['volatility_rank']
        row['expansion'] = fmean((row['momentum_rank'], row['up_share_rank'],
                                  row['expansion_size_rank'], row['pressure_rank']))
        row['support'] = fmean((row['moderate_rank'], row['near_vwap_rank'], row['quiet'],
                                row['pressure_rank'], row['drawdown_rank'], 1 - row['spread_rank']))
        row['pullback'] = fmean((1 - row['relative_tail_rank'], 1 - row['momentum_rank'],
                                 row['pressure_rank'], row['near_vwap_rank'], row['morning_rank']))
    picks = {key: original[key] for key in ('liquidity', 'composite')}
    for name in ('quiet', 'expansion', 'support', 'pullback', 'learn_net', 'learn_hit'):
        picks[name] = sorted(rows, key=lambda r: (-r[name], r['code']))[:count]
    picks['breadth'] = picks['support'] if breadth is not None and breadth >= 0.5 else []
    return picks


class VolumeStudy:
    def __init__(self, settings):
        self.settings = settings
        self.previous = {}
        self.day = None
        self.history = deque(maxlen=LOOKBACK)
        self.daily = []
        self.validation = []

    def observe(self, market, prior_picks=None, *, last=False):
        if self.day is not None:
            if self.day >= market.day:
                raise ValueError('量价学习要求交易日严格递增')
            self.resolve(market, prior_picks)
        self.day = market.day

    def resolve(self, market, picks):
        hits, net, pool = [], [], []
        for code, (group, order, eligible) in self.previous.items():
            label = outcome(market, code, 'reference')
            hits.append((group, label['hit']))
            value = net_label(market, code, order, self.settings)
            net.append((group, max(-0.05, min(0.05, value)) if value is not None else None))
            if eligible:
                pool.append(label)
        self.daily.append(dict(signal_date=self.day, label_date=market.day, candidates=len(hits),
                               learn_hit=fit_day(hits), learn_net=fit_day(net)))
        if picks is not None:
            selected = {key: summarize([outcome(market, row['code'], 'reference') for row in rows])
                        for key, rows in picks.items()}
            self.validation.append(dict(signal_date=self.day, label_date=market.day,
                                        pool=summarize(pool), selected=selected))

    def predict(self, market, settings):
        info, candidates = cross_section(market, settings)
        rejected = Counter()
        current, training, rows = {}, [], []
        budget = settings.capital * 100 // settings.count
        for row in candidates:
            code = row['code']
            features = path_features(market, row)
            if not features:
                rejected['incomplete_path_or_book'] += 1
                continue
            current[code] = features['volume'], features['tail_volume']
            request = limit_order(market, row, budget, settings)
            if not request['requested']:
                rejected['nominal_budget'] += 1
                continue
            row.update(features, limit_fen=request['limit_fen'])
            training.append(row)
            samples = [d[code] for d in self.history if code in d]
            if len(samples) < LOOKBACK:
                rejected['short_history'] += 1
                continue
            row.update(relative_volume=row['volume'] / median(v for v, _ in samples),
                       relative_tail=row['tail_volume'] / median(v for _, v in samples))
            rows.append(row)
        self.history.append(current)
        percentiles(training, FEATURES)
        # Fix the training groups before re-ranking within the five-day common pool.
        groups = {r['code']: buckets(r) for r in training}
        info.update(common_pool=len(rows), excluded=dict(rejected),
                    training_dates=[d['signal_date'] for d in self.daily[-LOOKBACK:]])
        picks = {}
        if len(self.daily) >= LOOKBACK:
            percentiles(rows, FEATURES)
            picks = score(rows, self.daily[-LOOKBACK:], info['breadth'], settings.count)
        # Only after the picks have been frozen, resolve the hypothetical auction fills.
        self.previous = {}
        for row in training:
            code = row['code']
            request = limit_order(market, row, budget, settings)
            order, _ = uncross(market, code, request, settings)
            self.previous[code] = groups[code], order, 'relative_tail' in row
        return info, picks

    def report(self):
        return dict(daily=self.daily, validation=self.validation)
