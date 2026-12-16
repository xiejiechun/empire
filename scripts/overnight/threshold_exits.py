"""保持相同买单，逐帧检查买一或按分钟检查冲高后的双模型转弱。"""
from . import adaptive_model as timing
from . import adaptive_study, contrast_exits, joint_study
from .portfolio import clock
from .threshold_model import TARGETS, rolling_level

POLICIES = ('touch', 'confirmed')
COSTS = contrast_exits.COSTS


def tick_exit(row, observed, level, stop):
    first = observed['first'].get(level)
    if not first or first['second'] >= stop:
        return None
    result = {}
    for cost in COSTS:
        start = first['second'] + (60 if cost == 'slow' else 30)
        sale = observed['orders'][str(start)]
        result[cost] = adaptive_study.settle_sale(row['order'], sale, start, 'tick', stress=cost == 'slip')
    return dict(signal=clock(first['second']), sales=result)


def confirmed_exit(row, inputs, original, level):
    _, triggers = contrast_exits.signals(inputs, original, threshold_bps=int(level))
    node = triggers.get('confirmed')
    if node is None or node == original['node']:
        return None
    choice = dict(node=node, reason='confirmed')
    return dict(signal=clock(timing.DECISIONS[node]),
                sales={k: adaptive_study.execute(row, row['order'], k, {'full': choice}) for k in COSTS})


def variants(day, source, observed):
    code = source['picks']['leader']
    item = source['outcomes'].get(code)
    if not item or not item['shares']:
        return {}
    row = next(r for r in day['candidates'] if r['code'] == code)
    held = next(r for r in day['rows'] if r['code'] == code)
    if item['buy'] != row['order']['buy'] or observed[code]['auction'] != held['auction']:
        raise ValueError('原买入或竞价错位')
    decision = item['decision']
    stop = timing.FORCE if decision['node'] is None else timing.DECISIONS[decision['node']]
    for key in COSTS:
        original = adaptive_study.execute(row, row['order'], key, {'full': decision})
        if original != item['sales'][key]:
            raise ValueError('原动态卖出无法复现')
    changes = {}
    for level in TARGETS:
        direct = tick_exit(row, observed[code], level, stop)
        confirmed = confirmed_exit(row, held['x'], decision, level)
        if direct:
            changes['touch' + level] = direct
        if confirmed:
            changes['confirmed' + level] = confirmed
    return changes


def effect(item, alternative):
    if not item or not item['shares']:
        return 0
    base = item['sales']['full']['net_fen']
    net = alternative['sales']['full']['net_fen'] if alternative else base
    return None if base is None or net is None else net - base


def choose(history, day, changes, leader):
    level = rolling_level(history, day['date'])
    diff = {k: effect(leader, changes.get('touch' + k)) for k in TARGETS}
    history.append(dict(due=day['due'], delta=diff))
    if level and 'touch' + level in changes:
        changes['rolling'] = changes['touch' + level]
    return level


def compare(days, rule, capital):
    paired = []
    changed = 0
    for d in days:
        leader = joint_study.chosen(d, 'leader')
        alt = leader
        if rule in d['changes']:
            changed += 1
            alt = dict(leader, sales={**leader['sales'], **d['changes'][rule]['sales']})
        paired.append(dict(date=d['date'], picks=dict(base='base', alt='alt'), outcomes=dict(base=leader, alt=alt)))
    summary = joint_study.compare(paired, 'alt', 'base', capital)
    del summary['swaps']
    known = [d for d in paired if d['date'] not in summary['missing']]
    if summary['missing']:
        comparable = joint_study.compare(known, 'alt', 'base', capital)
        summary.update(known_interval=comparable['paired'], known_drop_three=comparable['drop_three'])
    else:
        summary.update(known_interval=summary['paired'], known_drop_three=summary['drop_three'])
    metrics = {k: joint_study.metrics(paired, 'alt', k, capital) for k in COSTS}
    stress = {}
    for k in ('slow', 'slip'):
        values = [(joint_study.net(d, 'alt', k), joint_study.net(d, 'base', k)) for d in paired]
        stress[k] = dict(missing=sum(None in pair for pair in values),
                         known_delta=sum(a - b for a, b in values if a is not None and b is not None))
    return dict(changed=changed, comparison=summary, stats=metrics, stress=stress)
