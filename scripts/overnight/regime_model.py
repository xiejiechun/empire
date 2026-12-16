"""按 14:50 可见的市场广度和前五个信号日强股的次晨表现确定隔夜预算。"""
from statistics import fmean, median

import numpy as np

from . import adaptive_model as timing
from . import joint_model, joint_panel, threshold_entry, threshold_model

FULL = '20000'
HALF = '10000'
CURRENT = ('breadth', 'change', 'count')
HISTORY = ('gap', 'mark', 'low', 'missing_gap', 'missing_mark')
FEATURES = dict(combined=CURRENT + HISTORY, today=CURRENT, history=HISTORY)
POLICIES = ('fixed', 'half', 'positive', *FEATURES, 'binary')


def reveal(day, cross, cutoff, budget):
    """The opening and 09:55 marks describe the cohort even when the simulated order failed."""
    if not day['date'] < day['due'] <= cutoff:
        raise ValueError('次晨收益尚未揭晓')
    rows = joint_panel.strong(day['candidates'])
    if {r['code'] for r in rows} != cross.keys():
        raise ValueError('强势候选与竞价观察错位')
    gaps, marks, lows, labels = [], [], [], []
    for row in rows:
        price = cross[row['code']]
        morning = row['morning']
        ref = morning['base_fen']
        mark = morning['morning_fen'][4]
        if price and ref:
            gaps.append(price / ref - 1)
            lows.append(price * 100 <= ref * 98)
        if mark and ref:
            marks.append(mark / ref - 1)
        value = joint_model.target(row, budget)
        if value is not None:
            labels.append(value)
    return dict(date=day['date'], due=day['due'], gap=median(gaps) if gaps else None,
                mark=median(marks) if marks else None, low=fmean(lows) if lows else None,
                target=fmean(labels) if labels else None, known=len(labels), total=len(rows))


def inputs(day, history):
    recent = history[-5:]
    if any(h['due'] > day['date'] for h in recent):
        raise ValueError('市场环境使用了未来的早盘')
    breadth = day['market']['breadth']
    change = breadth - recent[-1]['x']['breadth'] if recent else 0.
    x = dict(breadth=breadth, change=change, count=len(joint_panel.strong(day['candidates'])))
    for name in ('gap', 'mark', 'low'):
        values = [h[name] for h in recent if h[name] is not None]
        x[name] = fmean(values) if values else 0.
        if name != 'low':
            x['missing_' + name] = int(not values)
    return x


def fit(history, cutoff, x):
    if not timing.WARMUP <= len(history) <= timing.WINDOW:
        raise ValueError('市场训练窗口长度不符')
    if any(not h['date'] < h['due'] <= cutoff for h in history):
        raise ValueError('训练收益尚未揭晓')
    valid = [h for h in history if h['target'] is not None]
    estimates = dict.fromkeys(FEATURES)
    models = {}
    if valid:
        labels = np.array([h['target'] for h in valid])
        for policy, keys in FEATURES.items():
            features = np.array([[h['x'][k] for k in keys] for h in valid], dtype=float)
            model = threshold_model.ridge(features, labels, np.ones(len(labels)))
            models[policy] = model
            estimates[policy] = float(np.dot([x[k] for k in keys], model['beta']) + model['intercept'])
    training = dict(first=history[0]['date'], last_label=history[-1]['due'], days=len(history),
                    usable=len(valid), models=models)
    return estimates, training


def allocation(score):
    if score is None or score <= 0:
        return None
    return HALF if score < .005 else FULL


def freeze(day, history):
    x = inputs(day, history)
    scores, training = fit(history, day['date'], x)
    leader = threshold_entry.freeze(day, ('300',))['300']
    picks = dict.fromkeys(POLICIES)
    if leader:
        picks.update(fixed=FULL, half=HALF, positive=FULL if x['mark'] > 0 else None)
        picks.update({k: allocation(v) for k, v in scores.items()})
        picks['binary'] = FULL if picks['combined'] else None
    return dict(date=day['date'], due=day['due'], leader=leader, picks=picks, x=x, scores=scores, training=training)


def walk(days, slots, budget):
    joint_model.validate(days)
    history, decisions = [], []
    previous = None
    for i, (day, slot) in enumerate(zip(days, slots, strict=True)):
        if day['date'] != slot['date'] or day['due'] != slot['due']:
            raise ValueError('日期与竞价回放不一致')
        if previous is not None:
            observed = reveal(days[i - 1], slots[i - 1]['cross'], day['date'], budget)
            history.append(dict(x=previous, **observed))
        if i < timing.WARMUP:
            previous = inputs(day, history)
            continue
        decision = freeze(day, history[-timing.WINDOW:])
        if decision['leader'] != slot['leader']:
            raise ValueError('原目标与减仓回放不一致')
        decisions.append(decision)
        previous = decision['x']
    return decisions, history
