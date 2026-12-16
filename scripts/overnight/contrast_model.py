"""按日期用已揭晓的开盘冲高对照训练 14:50 相对排序。"""
from fractions import Fraction
from itertools import pairwise
from math import log2

import numpy as np

from . import adaptive_model as timing
from . import forward_study, joint_model
from .replay import PATH_CLOCKS

NOON = PATH_CLOCKS.index(11 * 3600 + 30 * 60)
TAIL = PATH_CLOCKS.index(14 * 3600 + 30 * 60)
NAMES = ('first_share', 'up_share', 'pm_share', 'tail_share', 'pm_return', 'pullback',
         'strong_share', 'relative_volume', 'gain5', 'recent_volume', 'breakout')
RULES = ('leader', 'contrast', 'up')


def features(row):
    # Use the joint study's validation of timestamps, prices, limit and daily bars.
    joint_model.vector(row, 0, 'full')
    prices, volumes = row['prices'], row['volumes']
    total, price = volumes[-1], prices[-1]
    daily = row['daily']
    rising = sum(b - a for (p, q), (a, b) in zip(pairwise(prices), pairwise(volumes), strict=True) if q > p)
    strong = sum(p * 100 >= row['reference_fen'] * 107 for p in prices)
    return dict(first_share=volumes[0] / total, up_share=rising / total,
                pm_share=1 - volumes[NOON] / total, tail_share=1 - volumes[TAIL] / total,
                pm_return=price / prices[NOON] - 1, pullback=1 - price / max(prices),
                strong_share=strong / len(prices), relative_volume=total / row['typical_shares'],
                gain5=daily['gain5'], recent_volume=daily['recent_volume'], breakout=price / daily['high20'] - 1)


def vector(values):
    return np.array([log2(values[k]) if k in ('relative_volume', 'recent_volume') else values[k]
                     for k in NAMES])


def matches(rows, *, only=None):
    hits = [r for r in rows if r['morning']['hit'] is True and (only is None or r['code'] == only)]
    misses = [r for r in rows if r['morning']['hit'] is False]
    return list(forward_study.matched_pairs(hits, misses))


def labeled(day, values):
    pairs = matches(day['candidates'])
    diffs = [vector(values[a]) - vector(values[b]) for a, b, _ in pairs]
    return dict(date=day['date'], due=day['due'], differences=diffs)


def fit(history, cutoff):
    """Ridge applied to pair differences, no intercept. Each informative session weighs equally."""
    if not timing.WARMUP <= len(history) <= timing.WINDOW:
        raise ValueError('滚动历史长度不符')
    if any(not d['date'] < d['due'] <= cutoff for d in history):
        raise ValueError('当日 14:50 尚未揭晓的标签')
    batches = [d['differences'] for d in history if d['differences']]
    if not batches:
        return np.zeros(len(NAMES))
    x = np.vstack(batches)
    weight = np.concatenate([np.full(len(batch), 1 / len(batch)) for batch in batches]) / len(batches)
    rms = np.sqrt(weight @ (x ** 2))
    rms[rms == 0] = 1
    scaled = x / rms
    gram = scaled.T @ (weight[:, None] * scaled)
    return np.linalg.solve(gram + np.eye(len(NAMES)), weight @ scaled) / rms


def freeze(day, values, coefficients):
    """Freeze all three choices before reading the auction, fill and morning label."""
    if not day['market']['active'] or not day['candidates']:
        return dict.fromkeys(RULES), {}
    ranked = sorted(day['candidates'], key=lambda r: (-Fraction(r['price_fen'], r['reference_fen']), r['code']))
    peers = [r['code'] for r in ranked if forward_study.comparable_gap(ranked[0], r) is not None]
    scores = {c: float(vector(values[c]) @ coefficients) for c in peers}
    picks = dict(leader=peers[0], contrast=max(peers, key=scores.get),
                 up=max(peers, key=lambda c: values[c]['up_share']))
    return picks, scores


def walk(days):
    joint_model.validate(days)
    history = []
    for day in days:
        values = {r['code']: features(r) for r in day['candidates']}
        if len(history) >= timing.WARMUP:
            window = history[-timing.WINDOW:]
            beta = fit(window, day['date'])
            picks, scores = freeze(day, values, beta)
            sizes = [len(d['differences']) for d in window]
            training = dict(start=window[0]['date'], last_label=window[-1]['due'], pairs=sum(sizes),
                            sessions=sum(n > 0 for n in sizes), weights=dict(zip(NAMES, beta.tolist(), strict=True)))
            yield day, values, picks, scores, training
        history.append(labeled(day, values))
