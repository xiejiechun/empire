"""仅使用已揭晓早盘训练的双输出小型网络。"""
from dataclasses import dataclass
from statistics import median

import numpy as np

from . import adaptive_model as timing

SEEDS = (17, 43, 79)
BLOCK = 5
EPOCHS = 14
BATCH = 512
SCALE = .02
LAGS = 4
STATIC = len(timing.DAILY + timing.CALL)
STEP = len(timing.LIVE) + 1
PEERS = 6
INPUTS = STATIC + LAGS * STEP + 2 + PEERS
VIEWS = ('sequence', 'snapshot', 'solo')
BID = timing.NAMES.index('bid_gain')
GAP = timing.NAMES.index('gap')
FLOW = timing.NAMES.index('flow')
VWAP = timing.NAMES.index('vwap_gap')


@dataclass
class Day:
    date: str
    due: str
    codes: list[str]
    inputs: np.ndarray
    valid: np.ndarray


def signals(sample):
    """Build each stock's trailing window and leave-one-out peer context at each cutoff."""
    rows = sample['rows']
    codes = [r['code'] for r in rows]
    if len(set(codes)) != len(codes) or any(len(r['x']) != len(timing.DECISIONS) for r in rows):
        raise ValueError('重复股票或判断节点不完整')
    inputs = np.zeros((len(rows), len(timing.DECISIONS), INPUTS))
    valid = np.zeros(inputs.shape[:2], dtype=bool)
    for node in range(len(timing.DECISIONS)):
        available = {}
        for i, row in enumerate(rows):
            slot = inputs[i, node]
            if node:
                slot[STATIC + STEP:STATIC + STEP * LAGS] = inputs[i, node - 1, STATIC:STATIC + STEP * (LAGS - 1)]
            x = row['x'][node]
            if x is None or (not node and x[timing.NAMES.index('missing_call')]):
                continue
            valid[i, node] = True
            slot[:STATIC] = x[:STATIC]
            if node:
                slot[STATIC:STATIC + STEP - 1] = x[STATIC:]
                slot[STATIC + STEP - 1] = 1
                available[i] = (x[BID], x[FLOW], x[VWAP])
            else:
                available[i] = (x[GAP], x[timing.NAMES.index('auction_volume')], 0)
            slot[-PEERS - 2:-PEERS] = (float(node == 0), node / (len(timing.DECISIONS) - 1))
        for i, (change, flow, _) in available.items():
            if len(available) < 4:
                continue
            others = [v for j, v in available.items() if j != i]
            moves, sizes, gaps = zip(*others, strict=True)
            center = median(moves)
            inputs[i, node, -PEERS:] = (center, change - center, flow - median(sizes),
                                         median(gaps), sum(v > 0 for v in moves) / len(others), 1)
    if not np.isfinite(inputs).all():
        raise ValueError('存在非有限输入')
    return Day(sample['date'], sample['due'], codes, inputs, valid)


def view(data, name):
    if name == 'sequence':
        return data
    if name == 'snapshot':
        return np.concatenate((data[..., :STATIC + STEP], data[..., STATIC + LAGS * STEP:]), axis=-1)
    if name == 'solo':
        return data[..., :-PEERS]
    raise ValueError('未知输入方案')


def training(history, today, *, balance_days=False):
    """Give each stock one weight, optionally split one day's weight across its stocks."""
    if len(history) < timing.WARMUP or len(history) > timing.WINDOW:
        raise ValueError('训练窗口超出登记范围')
    xs, ys, weights, codes = [], [], [], set()
    previous = None
    for day, labels in history:
        if not day.date < day.due < today or previous is not None and day.date != previous:
            raise ValueError('历史早盘错序或训练集使用了当日及未来标签')
        previous = day.due
        if not day.codes:
            continue
        targets = np.asarray(labels, dtype=float)
        if targets.shape != day.valid.shape:
            raise ValueError('差额标签和节点错位')
        usable = day.valid & np.isfinite(targets)
        n = usable.sum(axis=1)
        xs.append(day.inputs[usable])
        ys.append(targets[usable])
        stock_weights = 1 / n[np.nonzero(usable)[0]]
        if balance_days and stock_weights.size:
            stock_weights /= np.count_nonzero(n)
        weights.append(stock_weights)
        codes.update(code for code, count in zip(day.codes, n, strict=True) if count)
    if not ys or sum(map(len, ys)) == 0:
        raise ValueError('历史窗口没有可用标签')
    y = np.concatenate(ys)
    w = np.concatenate(weights)
    return np.concatenate(xs), y, w / w.mean(), codes


def short_labels(day):
    """For completed training days only. Positive means the bid fell over three minutes."""
    future = 3
    bids = day.inputs[:, :, BID]
    available = day.valid & (np.abs(bids) < 3)
    usable = available[:, 1:-future] & available[:, 1 + future:]
    changes = (bids[:, 1:-future] - bids[:, 1 + future:]) * .03
    labels = np.full(bids.shape, np.nan)
    labels[:, 1:-future] = np.where(usable, changes, np.nan)
    return labels


def initial(size, rng):
    params = []
    for a, b in ((size, 16), (16, 8), (8, 2)):
        params.extend([rng.normal(0, (2 / (a + b)) ** .5, (a, b)), np.zeros(b)])
    return params


def forward(x, params):
    w1, b1, w2, b2, w3, b3 = params
    first = np.tanh(x @ w1 + b1)
    second = np.tanh(first @ w2 + b2)
    output = second @ w3 + b3
    output[:, 1] = 1 / (1 + np.exp(-np.clip(output[:, 1], -40, 40)))
    return first, second, output


def gradients(x, target, weights, params):
    first, second, predicted = forward(x, params)
    # Half squared error for the scaled return and binary cross entropy for its sign.
    error = (predicted - target) * weights[:, None] / len(x)
    d2 = (error @ params[4].T) * (1 - second ** 2)
    d1 = (d2 @ params[2].T) * (1 - first ** 2)
    return [x.T @ d1, d1.sum(axis=0), first.T @ d2, d2.sum(axis=0), second.T @ error, error.sum(axis=0)]


def fit(x, y, weights, seed):
    """Mini-batch Adam. Fixed epochs and learning rate, no tuning on the evaluation days."""
    rng = np.random.default_rng(seed)
    params = initial(x.shape[1], rng)
    first = [np.zeros_like(p) for p in params]
    second = [np.zeros_like(p) for p in params]
    targets = np.column_stack((np.clip(y, -.05, .05) / SCALE, y > 0))
    t = 0
    for _ in range(EPOCHS):
        permutation = rng.permutation(len(x))
        for start in range(0, len(x), BATCH):
            indices = permutation[start:start + BATCH]
            t += 1
            for i, grad in enumerate(gradients(x[indices], targets[indices], weights[indices], params)):
                first[i] = .9 * first[i] + .1 * grad
                second[i] = .999 * second[i] + .001 * grad ** 2
                mean = first[i] / (1 - .9 ** t)
                variance = second[i] / (1 - .999 ** t)
                params[i] -= .003 * mean / (np.sqrt(variance) + 1e-8)
    return params


def forecast(train, day, name):
    x, y, weights, _ = train
    raw = view(x, name)
    center = np.average(raw, axis=0, weights=weights)
    spread = np.maximum(np.sqrt(np.average((raw - center) ** 2, axis=0, weights=weights)), .35)
    normalized = np.clip((raw - center) / spread, -4, 4)
    evaluation = np.clip((view(day, name) - center) / spread, -4, 4)
    predictions = []
    for seed in SEEDS:
        params = fit(normalized, y, weights, seed)
        output = forward(evaluation, params)[2]
        output[:, 0] *= SCALE
        if not np.isfinite(output).all():
            raise ValueError('网络输出非有限值')
        predictions.append(output)
    return np.stack(predictions)
