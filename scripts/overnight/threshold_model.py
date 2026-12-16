"""用此前揭晓的次晨结果学习各档触及与开盘风险，独立冻结 14:50 目标。"""
from fractions import Fraction
from statistics import fmean

import numpy as np

from . import adaptive_model as timing
from . import contrast_model, joint_model
from .threshold_tape import LEVELS

TARGETS = tuple(map(str, LEVELS))
BUY = ('leader', *TARGETS, 'average', 'adjusted', 'gate')
PENALTY = 1.


def inputs(row, breadth):
    values = contrast_model.features(row)
    ref = row['reference_fen']
    return [*contrast_model.vector(values), row['price_fen'] / ref - 1, row['prices'][0] / ref - 1,
            row['daily']['body'], row['daily']['upper_wick'] or 0, breadth]


def training_day(day, x, tape):
    codes = list(x)
    y = []
    for code in codes:
        obs = tape['observations'][code]
        y.append([*(obs['hit'][k] for k in TARGETS), obs['low']])
    return dict(date=day['date'], due=day['due'], x=np.array(list(x.values()), dtype=float),
                y=np.array(y, dtype=float))


def ridge(features, labels, weights):
    """Weighted squared error plus L2 on slopes in training-standardized units."""
    w = weights / weights.sum()
    center, rate = w @ features, w @ labels
    diff = features - center
    std = np.sqrt(w @ (diff ** 2))
    std[std < 1e-10] = 1
    z = diff / std
    gram = z.T @ (z * w[:, None])
    beta = np.linalg.solve(gram + PENALTY * np.eye(len(std)), z.T @ (w * (labels - rate))) / std
    return dict(rate=float(rate), intercept=float(rate - center @ beta), beta=beta.tolist())


def fit(history, cutoff):
    """Per-target, equal-session ridge with unpenalized intercept and training-only scaling."""
    if not timing.WARMUP <= len(history) <= timing.WINDOW:
        raise ValueError('训练窗口长度不符')
    if any(not h['date'] < h['due'] <= cutoff for h in history):
        raise ValueError('14:50 使用了尚未结束的早盘')
    batches = [h for h in history if len(h['x'])]
    if not batches:
        return {}
    x = np.vstack([b['x'] for b in batches])
    y = np.vstack([b['y'] for b in batches])
    ids = np.repeat(np.arange(len(batches)), [len(b['x']) for b in batches])
    if not np.isfinite(x).all():
        raise ValueError('训练因子含无效值')
    result = {}
    for i, key in enumerate((*TARGETS, 'low')):
        mask = np.isfinite(y[:, i])
        if not mask.any():
            continue
        days = ids[mask]
        w = 1 / np.bincount(days)[days]
        result[key] = dict(n=len(days), sessions=len(set(days)), **ridge(x[mask], y[mask, i], w))
    return result


def freeze(day, x, fits):
    picks = dict.fromkeys(BUY)
    scores = {}
    for code, vector in x.items():
        estimate = {k: float(np.dot(vector, f['beta']) + f['intercept']) for k, f in fits.items()}
        # A wholly unobserved label gives every name the same score.
        values = {k: estimate.get(k, 0.) for k in (*TARGETS, 'low')}
        values['average'] = fmean(values[k] for k in TARGETS)
        values['adjusted'] = values['average'] - values['low']
        scores[code] = values
    if not day['market']['active'] or not x:
        return picks, scores
    order = sorted(day['candidates'], key=lambda r: (-Fraction(r['price_fen'], r['reference_fen']), r['code']))
    codes = [r['code'] for r in order]
    leader = codes[0]
    picks['leader'] = leader
    for k in (*TARGETS, 'average', 'adjusted'):
        picks[k] = max(codes, key=lambda c: scores[c][k])
    if 'low' not in fits or scores[leader]['low'] <= fits['low']['rate']:
        picks['gate'] = leader
    return picks, scores


def walk(panel, tape):
    joint_model.validate(panel['days'])
    if list(LEVELS) != tape['levels']:
        raise ValueError('档位不一致')
    history = []
    for day, extra in zip(panel['days'], tape['days'], strict=True):
        x = {r['code']: inputs(r, day['market']['breadth']) for r in day['candidates']}
        if (day['date'] != extra['date'] or day['due'] != extra['due']
                or x.keys() != extra['observations'].keys()):
            raise ValueError('新增早盘数据与候选错位')
        if len(history) >= timing.WARMUP:
            window = history[-timing.WINDOW:]
            fits = fit(window, day['date'])
            picks, scores = freeze(day, x, fits)
            training = dict(first=window[0]['date'], last_label=window[-1]['due'], models=fits)
            yield day, extra['observations'], picks, scores, training
        history.append(training_day(day, x, extra))


def rolling_level(past, cutoff):
    """Only past leader trades with a common, settled result across all tick thresholds."""
    history = past[-timing.WINDOW:]
    if any(d['due'] > cutoff for d in history):
        raise ValueError('卖出档位使用了未揭晓的结果')
    if len(history) < timing.WARMUP:
        return None
    common = [d['delta'] for d in history if None not in d['delta'].values()]
    sums = {k: sum(v[k] for v in common) for k in TARGETS}
    best = max(TARGETS, key=sums.get)
    return best if sums[best] > 0 else None
