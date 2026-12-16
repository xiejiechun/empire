"""Time-specific, rolling estimates of the benefit of selling before the deadline."""
from collections import deque
from math import sumprod
from statistics import fmean

from .portfolio import clock
from .replay import OPEN

DECISIONS = (OPEN - 240, *range(OPEN + 30, OPEN + 23 * 60, 60))
FORCE = OPEN + 24 * 60
CUTOFF = OPEN + 25 * 60
WARMUP = 20
WINDOW = 60
MIN_ROWS = 100
DAILY = ('gain', 'close_position', 'relative_volume', 'distance_high', 'gain5', 'late_change', 'late_volume')
CALL = ('gap', 'auction_volume', 'auction_move', 'last_move', 'missing_call', 'missing_indication')
LIVE = ('bid_gain', 'momentum', 'drawdown', 'flow', 'acceleration', 'vwap_gap', 'imbalance')
NAMES = DAILY + CALL + LIVE
BID_GAIN = NAMES.index('bid_gain') - len(NAMES)
VWAP_GAP = NAMES.index('vwap_gap') - len(NAMES)
GROUPS = dict(full=(0, 1, 2), intraday=(2,), no_call=(0, 2), no_daily=(1, 2))


def indices(model, node):
    groups = (DAILY, CALL, LIVE)
    # The first acceleration uses 09:25 matched shares to separate the opening print.
    omit_acceleration = node == 1 and 1 not in GROUPS[model]
    return [NAMES.index(name) for group in GROUPS[model] if group != 2 or node
            for name in groups[group] if not (omit_acceleration and name == 'acceleration')]


def ridge(xs, ys):
    """Centered normal equations with positive L2 penalty on slopes only."""
    columns = list(zip(*xs, strict=True))
    center = [fmean(c) for c in columns]
    columns = [[x - m for x in c] for c, m in zip(columns, center, strict=True)]
    avg = fmean(ys)
    target = [y - avg for y in ys]
    equations = []
    for i, col in enumerate(columns):
        row = [sumprod(col, other) for other in columns]
        row[i] += .1 * len(ys)
        equations.append(row + [sumprod(col, target)])
    # The penalized Gram matrix is positive definite, including constant columns.
    for i, row in enumerate(equations):
        for other in equations[i + 1:]:
            ratio = other[i] / row[i]
            for j in range(i, len(row)):
                other[j] -= ratio * row[j]
    slopes = [0.0] * len(columns)
    for i in reversed(range(len(columns))):
        row = equations[i]
        slopes[i] = (row[-1] - sumprod(row[i + 1:-1], slopes[i + 1:])) / row[i]
    return avg - sumprod(center, slopes), slopes


def fit(rows, model, node):
    selected = indices(model, node)
    if not selected or len(rows) < MIN_ROWS:
        return None
    x = [[values[i] for i in selected] for values, _ in rows]
    y = [max(-.05, min(.05, diff)) for _, diff in rows]
    intercept, weights = ridge(x, y)
    return dict(n=len(rows), intercept=intercept, indices=selected, weights=weights)


class History:
    def __init__(self):
        self.days = deque(maxlen=WINDOW)

    def reveal(self, sample):
        if self.days and self.days[-1][0] >= sample['due']:
            raise ValueError('重复或倒序揭晓早盘样本')
        by_node = [[] for _ in DECISIONS]
        for item in sample['rows']:
            for rows, x, y in zip(by_node, item['x'], item['y'], strict=True):
                if x is not None and y is not None:
                    rows.append((x, y))
        self.days.append((sample['due'], by_node))

    def train(self, today):
        if self.days and self.days[-1][0] >= today:
            raise ValueError('不得在当日早盘使用当日卖出结果训练')
        fits = {key: [] for key in GROUPS}
        for node in range(len(DECISIONS)):
            rows = []
            if len(self.days) >= WARMUP:
                rows = [entry for _, buckets in self.days for entry in buckets[node]]
            for key in fits:
                fits[key].append(fit(rows, key, node))
        return fits


def weakening(values):
    _, momentum, drawdown, _, acceleration, gap, imbalance = values[-len(LIVE):]
    return momentum < 0 and drawdown <= -.25 and gap < 0 and (imbalance < 0 or acceleration > 0)


def activate(past):
    days = [diffs for diffs in past if diffs]
    total = sum(map(len, days))
    unknown = sum(row.count(None) for row in days)
    edge = fmean(fmean(row) for row in days) if days and not unknown else None
    return dict(days=len(days), total=total, unknown=unknown, edge=edge,
                active=total >= 20 and len(days) >= 5 and edge is not None and edge > 0)


def decide(observations, fits, *, mode='direct'):
    """Read only the current feature vector. No later tape, fills or labels."""
    path = []
    previous = False
    watch = None
    for i, (now, values, model) in enumerate(zip(DECISIONS, observations, fits, strict=True)):
        score = None
        if model is not None and values is not None:
            x = [values[j] for j in model['indices']]
            score = model['intercept'] + sumprod(x, model['weights'])
        path.append(dict(time=clock(now), score=score, n=model['n'] if model else 0))
        if mode == 'direct':
            triggered = score is not None and (score >= .006 or previous and score >= .003)
        elif mode in ('confirmed', 'persistent'):
            positive = i > 0 and score is not None and score > 0
            weak = positive and weakening(values)
            if mode == 'persistent':
                triggered = positive and watch is not None and values[VWAP_GAP] < 0 and values[BID_GAIN] < watch
                watch = values[BID_GAIN] if weak else None
            else:
                triggered = weak
        else:
            raise ValueError('未知提前退出规则')
        if triggered:
            return dict(node=i, path=path, reason='auction' if not i else 'intraday')
        previous = score is not None and score >= .003
    return dict(node=None, path=path, reason='deadline')


def ready_time(node, delay=30):
    if node is None:
        return FORCE
    return max(OPEN, DECISIONS[node] + delay)
