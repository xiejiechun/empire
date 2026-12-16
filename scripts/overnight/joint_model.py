"""14:50 价量与日 K 排序，及下一交易日开盘后的独立卖出决策。"""
from math import log2

import numpy as np

from . import adaptive_model as timing
from . import adaptive_study as ledger
from . import joint_diagnostics, neural_replay, paths
from . import neural_model as net
from .replay import PATH_CLOCKS

FEATURES = ('full', 'no_daily', 'no_flow')
SEEDS = tuple(f'seed{k}' for k in net.SEEDS)
MODELS = ('leader', *FEATURES, *SEEDS, 'positive', 'matched', 'blend', 'hit')


def vector(row, breadth, name):
    """Only read the frozen tape and bars ending on the previous trading date."""
    ref, price, daily = row['reference_fen'], row['price_fen'], row['daily']
    if (not daily or len(daily['bars']) != 20 or daily['bars'][-1][3] != ref
            or len(row['prices']) != len(PATH_CLOCKS) or row['prices'][-1] != price
            or len(row['volumes']) != len(PATH_CLOCKS) or price >= row['upper_fen']
            or price * 100 < ref * 107 or row['prices'][0] * 100 < ref * 103):
        raise ValueError('候选不满足已登记的时间、涨幅或日 K 条件')
    prices, combined = paths.vectors(row)
    values = [*(prices if name == 'no_flow' else combined), breadth / .2]
    if name != 'no_daily':
        values.extend((daily['body'] / .05, daily['upper_wick'] or 0, daily['lower_wick'] or 0,
                       daily['gain5'] / .1, (ref / daily['high20'] - 1) / .1,
                       (ref / 100 / daily['ma5'] - 1) / .05, (ref / 100 / daily['ma20'] - 1) / .1,
                       log2(daily['recent_volume']), log2(daily['last_volume'])))
    if not np.isfinite(values).all():
        raise ValueError('非有限信号')
    return values


def target(row, budget):
    """Relative to the slot budget, including days when it stayed in cash."""
    if not row['check']['accepted'] or not row['order']['buy']:
        return 0.
    result = ledger.execute(row, row['order'], 'force', {})
    return result['net_fen'] / budget if not result['remaining'] else None


def validate(days):
    neural_replay.check_dates(days)
    for i, day in enumerate(days):
        if day['history_end'] >= day['date'] or i and day['history_end'] != days[i - 1]['date']:
            raise ValueError('日 K 包含信号日或历史错位')
        codes = set()
        for row in day['candidates']:
            order = row['order']
            if (row['code'] in codes or row['code'] != order['code'] or order['date'] != day['date']
                    or order['due'] != day['due'] or row['check']['code'] != row['code']):
                raise ValueError('候选重复、复核或成交错位')
            codes.add(row['code'])


def train_rows(history, cutoff, budget, *, predict_hit=False):
    if not timing.WARMUP <= len(history) <= timing.WINDOW:
        raise ValueError('训练天数超出范围')
    samples = []
    for day in history:
        if not day['date'] < day['due'] <= cutoff:
            raise ValueError('买入训练标签尚未揭晓')
        if predict_hit:
            valid = [(row, net.SCALE if row['morning']['hit'] else -net.SCALE)
                     for row in day['candidates'] if row['morning']['hit'] is not None]
        else:
            valid = [(row, value) for row in day['candidates'] if (value := target(row, budget)) is not None]
        for row, y in valid:
            samples.append((row, day['market']['breadth'], y, 1 / len(valid)))
    if not samples:
        raise ValueError('训练区间没有可用结果')
    return samples


def forecast(samples, test, name):
    x = np.array([vector(row, breadth, name) for row, breadth, _, _ in samples])
    y = np.array([v[2] for v in samples])
    weights = np.array([v[3] for v in samples])
    return net.forecast((x, y, weights / weights.mean(), None), test, 'sequence')


def buy_scores(history, evaluation, budget):
    samples = train_rows(history, evaluation[0]['date'], budget)
    events = train_rows(history, evaluation[0]['date'], budget, predict_hit=True)
    counts = dict(training=len(samples), hit_training=len(events))
    pending = [(d, row) for d in evaluation for row in d['candidates']]
    scores = {(d['date'], row['code']): {} for d, row in pending}
    if not pending:
        return scores, counts, {}
    for name in FEATURES:
        test = np.array([vector(row, d['market']['breadth'], name) for d, row in pending])
        if name == 'full':
            probabilities = forecast(events, test, name)[:, :, 1].mean(axis=0)
            test = joint_diagnostics.shuffle(test, pending)
        predictions = forecast(samples, test, name)
        if name == 'full':
            shuffled = joint_diagnostics.choices(predictions, pending)
        for j, (day, row) in enumerate(pending):
            score = scores[day['date'], row['code']]
            edge, probability = predictions[:, j].mean(axis=0)
            score[name] = float(edge)
            if name == 'full':
                score['probability'] = float(probability)
                score['hit'] = float(probabilities[j])
                for key, value in zip(SEEDS, predictions[:, j, 0], strict=True):
                    score[key] = float(value)
    return scores, counts, shuffled


def freeze(day, scores):
    """Resolve all 14:50 targets before applying any closing call checks."""
    picks = dict.fromkeys(MODELS)
    rows = day['candidates']
    if not day['market']['active'] or not rows:
        return picks
    ranked = sorted(rows, key=lambda r: (-r['price_fen'] / r['reference_fen'], r['code']))
    picks['leader'] = ranked[0]['code']
    for name in (*FEATURES, *SEEDS, 'hit'):
        best = max(ranked, key=lambda r: scores[day['date'], r['code']][name])
        picks[name] = best['code']
    order = sorted(ranked, key=lambda r: -scores[day['date'], r['code']]['full'])
    model_ranks = {r['code']: i for i, r in enumerate(order)}
    _, selected = min(enumerate(ranked), key=lambda pair: pair[0] + model_ranks[pair[1]['code']])
    picks['blend'] = selected['code']
    if scores[day['date'], picks['full']]['full'] > 0:
        picks.update(positive=picks['full'], matched=picks['leader'])
    return picks


def exits(history, features, evaluation, live):
    """The two frozen sell networks train only on completed mornings before this block."""
    cutoff = evaluation[0]['due']
    cash = [(x, [item['y'] for item in day['rows']]) for day, x in zip(history, features, strict=True)]
    short = [(x, net.short_labels(x)) for x in features]
    current = np.concatenate([d.inputs for d in live]).reshape(-1, net.INPUTS)
    predictions = []
    for labels in (cash, short):
        train = net.training(labels, cutoff, balance_days=True)
        predictions.append(net.forecast(train, current, 'sequence').mean(axis=0))
    cursor = 0
    result = {}
    for day, data in zip(evaluation, live, strict=True):
        candidates = {r['code'] for r in day['candidates']}
        for j, row in enumerate(day['rows']):
            block = slice(cursor, cursor + len(timing.DECISIONS))
            cursor = block.stop
            if row['code'] in candidates:
                result[day['date'], row['code']] = neural_replay.decision(
                    row['x'], data.valid[j], predictions[0][block], short=predictions[1][block])
    if cursor != len(current):
        raise ValueError('卖出预测与持仓未对齐')
    return result


def outcome(day, row, decisions):
    order = row['order']
    check = row['check']
    code = row['code']
    info = dict(code=code, price_fen=row['price_fen'], reference_fen=row['reference_fen'],
                gain=row['price_fen'] / row['reference_fen'] - 1,
                accepted=check['accepted'], status=order['status'] if check['accepted'] else check['reason'],
                shares=0, decision=None, sales={}, morning=row['morning'], typical_shares=row['typical_shares'])
    if check['accepted'] and order['buy']:
        choice = decisions[day['date'], code]
        info.update(shares=order['buy']['shares'], buy=order['buy'], decision=choice, auction=order['auction'])
        for key in ('full', 'force', 'slow', 'slip', 'force_slip'):
            info['sales'][key] = ledger.execute(row, order, key, {'full': choice})
    return info


def walk(panel):
    days = panel['days']
    validate(days)
    settings = panel['settings']
    budget = settings['capital'] * 100 // settings['count']
    features = [net.signals(day) for day in days]
    output, windows = [], []
    for start in range(timing.WARMUP, len(days), net.BLOCK):
        begin = max(0, start - timing.WINDOW)
        block = slice(start, start + net.BLOCK)
        history = days[begin:start]
        evaluation = days[block]
        scores, counts, shuffled = buy_scores(history, evaluation, budget)
        selections = [freeze(day, scores) for day in evaluation]
        decisions = exits(history, features[begin:start], evaluation, features[block])
        windows.append(dict(start=history[0]['date'], last_label=history[-1]['due'], **counts,
                            first=evaluation[0]['date'], last=evaluation[-1]['date']))
        for day, picks in zip(evaluation, selections, strict=True):
            outcomes = {}
            for row in day['candidates']:
                info = outcome(day, row, decisions)
                info['scores'] = scores[day['date'], row['code']]
                outcomes[row['code']] = info
            output.append(dict(date=day['date'], due=day['due'], picks=picks, outcomes=outcomes,
                               shuffled=shuffled.get(day['date'], {}) if picks['full'] else {},
                               market=day['market']))
    return dict(windows=windows, days=output, capital=settings['capital'] * 100, budget=budget,
                assumed_limits=panel['summary']['assumed_limits'], seeds=net.SEEDS, numpy=np.__version__)
