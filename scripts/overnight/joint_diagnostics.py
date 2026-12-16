"""保持网络不变，在同一天的候选之间交换特征组，另查各涨幅段次日量价。"""
from collections import Counter
from itertools import groupby

import numpy as np

from . import neural_study
from .replay import PATH_CLOCKS

DRAWS = 200
SEED = 20261216
POINTS = len(PATH_CLOCKS)
COLUMNS = {'flow': slice(POINTS, 2 * POINTS + 1), 'daily': slice(2 * POINTS + 2, None)}


def shuffle(matrix, pending):
    """Use one permutation per draw and date for both feature groups."""
    copies = np.broadcast_to(matrix, (2, DRAWS, *matrix.shape)).copy()
    if matrix.shape != (len(pending), 2 * POINTS + 2 + 9):
        raise ValueError('置换输入与 46 价、47 量、市场、9 项日 K 不匹配')
    for stamp, indices in groupby(range(len(pending)), lambda i: pending[i][0]['date']):
        group = list(indices)
        if len(group) < 2:
            continue
        rng = np.random.default_rng([SEED, int(stamp.replace('-', ''))])
        order = np.array([rng.permutation(group) for _ in range(DRAWS)])
        span = slice(group[0], group[-1] + 1)
        for j, cols in enumerate(COLUMNS.values()):
            copies[j, :, span, cols] = matrix[order, cols]
    return np.concatenate((matrix, copies.reshape(-1, matrix.shape[1])))


def choices(predictions, pending):
    scores = predictions[:, :, 0].mean(axis=0).reshape(1 + 2 * DRAWS, len(pending))
    results = {}
    for stamp, indices in groupby(range(len(pending)), lambda i: pending[i][0]['date']):
        def rank(i):
            row = pending[i][1]
            return -row['price_fen'] / row['reference_fen'], row['code']

        ranked = sorted(indices, key=rank)
        codes = [pending[i][1]['code'] for i in ranked]
        selected = np.argmax(scores[1:, ranked], axis=1).reshape(2, DRAWS)
        results[stamp] = {key: [codes[i] for i in selections]
                          for key, selections in zip(COLUMNS, selected, strict=True)}
    return results


def permutations(days):
    missing = []
    total, count, original = 0, 0, 0
    displaced = {k: np.zeros(DRAWS, dtype=int) for k in COLUMNS}
    changed = Counter()
    for day in days:
        if not day['picks']['full'] or len(day['outcomes']) < 2:
            continue
        total += 1
        returns = {code: row['sales']['full']['net_fen'] if row['shares'] else 0
                   for code, row in day['outcomes'].items()}
        if None in returns.values():
            missing.append(day['date'])
            continue
        count += 1
        best = day['picks']['full']
        original += returns[best]
        for name, codes in day['shuffled'].items():
            changed[name] += sum(c != best for c in codes)
            displaced[name] += [returns[c] for c in codes]
    estimates = {}
    for name, values in displaced.items():
        if count:
            gap = original - values
            low, high = np.quantile(gap, [.025, .975])
            estimates[name] = dict(mean_fen=float(gap.mean()), low_fen=float(low), high_fen=float(high),
                                   changed=changed[name] / (count * DRAWS),
                                   positive=float((gap > 0).mean()))
    return dict(total=total, count=count, missing=missing, original_fen=original, draws=DRAWS,
                seed=SEED, estimates=estimates)


def opening(group):
    known = [r['morning']['hit'] for r in group if r['morning']['hit'] is not None]
    path = []
    for i in (0, 1, 4):
        gains, volumes = [], []
        for row in group:
            m = row['morning']
            if m['base_fen'] and m['morning_fen'][i] and m['morning_shares'][i] is not None:
                gains.append(m['morning_fen'][i] / m['base_fen'] - 1)
                volumes.append(m['morning_shares'][i] / row['typical_shares'])
        path.append(dict(known=len(gains), change=neural_study.mean(gains), volume=neural_study.mean(volumes)))
    return dict(targets=len(group), known=len(known), hits=sum(known), path=path)


def bands(days, budget):
    groups = {k: [] for k in (7, 9, 10, 15)}
    for day in days:
        if day['market']['active']:
            for row in day['outcomes'].values():
                label = max(k for k in groups if row['price_fen'] * 100 >= row['reference_fen'] * (100 + k))
                groups[label].append(row)
    results = {}
    for threshold, group in groups.items():
        values = [r['sales']['full']['net_fen'] if r['shares'] else 0 for r in group]
        results[threshold] = dict(**opening(group), unknown=values.count(None),
                                  net=neural_study.mean([x / budget for x in values if x is not None]))
    return results
