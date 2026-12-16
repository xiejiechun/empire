"""比较 14:50 环境择时和相同目标的两档预算，保留次晨双模型与未清仓结果。"""
import argparse
import csv
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

import numpy as np

from . import adaptive_model as timing
from . import joint_model, joint_study, threshold_entry, threshold_model, threshold_study
from . import regime_model as model

SEED = 20261216
DRAWS = 10_000


def outcomes(day, slot, baseline):
    code = slot['leader']
    order = slot['order']
    if code != baseline['picks']['leader'] or baseline['date'] != day['date'] or baseline['due'] != day['due']:
        raise ValueError('两档预算未冻结同一目标')
    if not code:
        if order:
            raise ValueError('空仓日有减仓订单')
        return {}
    if (order['code'] != code or order['date'] != day['date'] or order['due'] != day['due']
            or order['budget_fen'] != 1_000_000):
        raise ValueError('减仓订单不一致')
    original = baseline['outcomes'][code]
    row = next(r for r in day['candidates'] if r['code'] == code)
    small = dict(row, order=order, executions=slot.get('executions', {}))
    choices = {(day['date'], code): original['decision']}
    reduced = joint_model.outcome(day, small, choices)
    if reduced['shares'] > original['shares']:
        raise ValueError('减仓结果股数超出原始成交')
    return {model.FULL: original, model.HALF: reduced}


def attribution(record, slot):
    """Post-trade audit of the original trade. No assumed fills at the opening price."""
    original = joint_study.chosen(record, 'fixed')
    if not original or not original['shares']:
        return None
    base = joint_study.net(record, 'fixed', 'full')
    current = joint_study.net(record, 'combined', 'full')
    budget = record['picks']['combined']
    group = 'full'
    if budget is None:
        group = 'cash'
    elif budget == model.HALF:
        small = record['outcomes'][model.HALF]
        group = 'lot' if small['status'] == 'insufficient_cash' else 'reduced'
    cross = slot['cross'][original['code']]
    gap = cross * original['shares'] - original['buy']['value_fen'] if cross else None
    volume = original['morning']['morning_shares'][0]
    return dict(group=group, delta=current - base if None not in (current, base) else None, cross=cross,
                gap_fen=gap, after_fen=base - gap if None not in (base, gap) else None,
                volume_ratio=volume / original['typical_shares'] if volume is not None else None)


def randomize(days, key):
    """Keep the realized allocation counts, shuffling only among fully observable target days."""
    pairs = []
    budgets = []
    for d in days:
        if not d['leader']:
            continue
        small = joint_study.net(d, 'half', 'full')
        large = joint_study.net(d, 'fixed', 'full')
        if None in (small, large):
            continue
        pairs.append([0, small, large])
        budgets.append((None, model.HALF, model.FULL).index(d['picks'][key]))
    if not pairs:
        return None
    net = np.array(pairs, dtype=np.int64)
    index = np.arange(len(pairs))
    actual = int(net[index, budgets].sum())
    rng = np.random.default_rng(SEED)
    shuffled = rng.permuted(np.tile(budgets, (DRAWS, 1)), axis=1)
    distribution = net[index, shuffled].sum(axis=1)
    shifts = [int(net[index, np.roll(budgets, i)].sum()) for i in index]
    return dict(targets=len(pairs), actual=actual, mean=float(distribution.mean()),
                bounds=np.quantile(distribution, [.025, .975]).tolist(),
                at_least_actual=float((distribution >= actual).mean()),
                rotations_at_least_actual=sum(v >= actual for v in shifts))


def compare(days, key, capital):
    raw = joint_study.compare(days, key, 'fixed', capital)
    known = [d for d in days if d['date'] not in raw['missing']]
    common = joint_study.compare(known, key, 'fixed', capital) if raw['missing'] else raw
    changes = [joint_study.net(d, key, 'full') - joint_study.net(d, 'fixed', 'full') for d in known]
    return dict(all=raw, common=common, days=len(known),
                saved=sum(v for v in changes if v > 0), missed=-sum(v for v in changes if v < 0),
                randomized=randomize(days, key))


def analyze(panel, slots, previous=None):
    days = panel['days']
    settings = panel['settings']
    capital = settings['capital'] * 100
    budget = capital // settings['count']
    floor = panel['summary'].get('opening_floor_bps', 300)
    if capital != 10_000_000 or budget != 2_000_000 or floor not in (200, 300):
        raise ValueError('需要十万元本金、两万元原预算及已支持的入池门槛')
    records, history = model.walk(days, slots['days'], budget)
    levels = [k for k in threshold_model.TARGETS if int(k) >= floor]
    if previous is None:
        base = threshold_entry.replay_levels(panel, levels)
    else:
        base = threshold_entry.replay(panel, previous, levels)
    for item, day, slot, original in zip(records, days[timing.WARMUP:], slots['days'][timing.WARMUP:], base, strict=True):
        item['outcomes'] = outcomes(day, slot, original)
        item['attribution'] = attribution(item, slot)
        item['entry'] = {k: dict(code=original['picks'][k], net_fen=joint_study.net(original, k, 'full'))
                         for k in levels}
    result = {}
    for key in model.POLICIES:
        stats = {rule: joint_study.metrics(records, key, rule, capital) for rule in joint_study.EXITS}
        counts = Counter(d['picks'][key] or '0' for d in records if d['leader'])
        result[key] = dict(stats=stats, allocations=dict(counts))
        if key != 'fixed':
            result[key]['comparison'] = compare(records, key, capital)
    return dict(capital=capital, budget=budget, first=records[0]['date'], last=records[-1]['date'],
                assumed_limits=panel['summary']['assumed_limits'], features=model.FEATURES, history=history,
                levels={k: threshold_study.buy_result(base, k, capital) for k in levels}, policies=result,
                seed=SEED, draws=DRAWS, days=records, numpy=np.__version__, coverage=slots['summary'])


def export(report, stream):
    writer = csv.writer(stream)
    writer.writerow(['信号日', '次日', '策略', '14:50原目标', '上涨占比', '较昨日变化', '强势股数',
                     '近五日平均竞价中位数', '近五日平均09:55前涨幅中位数', '近五日平均低开比例',
                     '训练标签截止', '有效训练日', '预测收益率', '预算(元)', '委托状态', '股数', '买入金额(分)',
                     '卖出信号', '可执行', '末笔成交', '卖出状态', '余股', '净损益(分)', '60秒(分)', '5基点(分)',
                     '主模型归因', '主模型增益(分)', '基准竞价价(分)', '基准隔夜价差(分)', '基准开盘后含费用(分)',
                     '基准首五分钟相对量'])
    for d in report['days']:
        x = d['x']
        audit = d['attribution'] or {}
        for key in model.POLICIES:
            item = joint_study.chosen(d, key) or {}
            sale = item.get('sales', {}).get('full', {})
            signal = None
            if sale:
                choice = item['decision']
                signal = choice['path'][-1]['time'] if choice['node'] is not None else '截止退出'
            writer.writerow([d['date'], d['due'], key, d['leader'], x['breadth'], x['change'], x['count'],
                             None if x['missing_gap'] else x['gap'], None if x['missing_mark'] else x['mark'],
                             None if x['missing_gap'] else x['low'], d['training']['last_label'],
                             d['training']['usable'], d['scores'].get(key), d['picks'][key] or 0,
                             item.get('status', '空仓'), item.get('shares', 0), item.get('buy', {}).get('value_fen'),
                             signal, sale.get('ready'), sale.get('last'), sale.get('status'), sale.get('remaining', 0),
                             *(joint_study.net(d, key, k) for k in ('full', 'slow', 'slip')),
                             *(audit.get(k) for k in ('group', 'delta', 'cross', 'gap_fen', 'after_fen', 'volume_ratio'))])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('slots', type=Path)
    parser.add_argument('--previous', type=Path, help='有原联合研究结果时逐股复核')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--csv', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error('请指定新的报告和明细路径')
    body, extra = args.panel.read_bytes(), args.slots.read_bytes()
    digest = sha256(body).hexdigest()
    slots = json.loads(extra)
    if slots['report_sha256'] != digest:
        parser.error('减仓订单与原面板不符')
    prior = args.previous.read_bytes() if args.previous else None
    previous = json.loads(prior) if prior is not None else None
    if previous is not None and previous['panel_sha256'] != digest:
        parser.error('原研究与面板不符')
    report = analyze(json.loads(body), slots, previous)
    report.update(panel_sha256=digest, slots_sha256=sha256(extra).hexdigest(),
                  previous_sha256=sha256(prior).hexdigest() if prior else None)
    content = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    with args.csv.open('x', encoding='utf-8-sig', newline='') as stream:
        export(report, stream)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(report['first'], report['last'], report['policies']['combined']['stats']['full'])


if __name__ == '__main__':
    main()
