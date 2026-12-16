"""滚动训练 14:50 排序，按固定名额比较换股、择日和次日动态卖出。"""
import argparse
import csv
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from . import adaptive_study as ledger
from . import joint_diagnostics, neural_study, setup_study
from . import joint_model as model

EXITS = ('full', 'force', 'slow', 'slip', 'force_slip')


def chosen(day, key):
    code = day['picks'][key]
    return day['outcomes'][code] if code else None


def net(day, key, rule):
    row = chosen(day, key)
    return row['sales'][rule]['net_fen'] if row and row['shares'] else 0


def metrics(days, key, rule, capital):
    picks = [v for day in days if (v := chosen(day, key))]
    trades = [dict(exits=v['sales']) for v in picks if v['shares']]
    values = [net(day, key, rule) for day in days]
    stats = ledger.stats(trades, rule, capital)
    unfilled = Counter(v['status'] for v in picks if not v['shares'])
    stats.update(targets=len(picks), orders=sum(v['accepted'] for v in picks), unfilled=dict(unfilled),
                 days=len(days), realized=sum(v for v in values if v is not None),
                 drop_three=sum(sorted(values)[:-3]) if None not in values else None)
    return stats


def compare(days, key, base, capital):
    differences = []
    curves = [[], []]
    balances = [capital, capital]
    swaps = 0
    missing = []
    for day in days:
        left, right = day['picks'][key], day['picks'][base]
        swaps += left != right
        pair = [net(day, k, 'full') for k in (key, base)]
        if None in pair:
            missing.append(day['date'])
            continue
        for i, change in enumerate(pair):
            curves[i].append(1 + change / balances[i])
            balances[i] += change
        differences.append(pair[0] - pair[1])
    return dict(swaps=swaps, better=sum(v > 0 for v in differences), worse=sum(v < 0 for v in differences),
                missing=missing, known_delta=sum(differences), delta=None if missing else sum(differences),
                drop_three=None if missing else sum(sorted(differences)[:-3]),
                paired=None if missing or len(days) < setup_study.BLOCK else setup_study.paired_blocks(*curves))


def diagnostics(days):
    rows = [v for d in days if d['market']['active'] for v in d['outcomes'].values()]
    known = [v for v in rows if not v['shares'] or v['sales']['force']['net_fen'] is not None]
    labels = [(r['scores']['probability'], bool(r['shares'] and r['sales']['force']['net_fen'] > 0))
              for r in known]
    ranked = []
    for d in days:
        if not d['market']['active'] or len(d['outcomes']) < 2:
            continue
        items = sorted(d['outcomes'].values(), key=lambda r: r['scores']['full'], reverse=True)
        values = [r['sales']['full']['net_fen'] if r['shares'] else 0 for r in items]
        if None in values:
            continue
        ranked.append(values[0] - fmean(values))
    hits = [(r['scores']['hit'], r['morning']['hit']) for r in rows if r['morning']['hit'] is not None]
    return dict(active_candidates=len(rows), known=len(known), auc=neural_study.auc(labels),
                hit_known=len(hits), hit_auc=neural_study.auc(hits),
                predicted=neural_study.mean([p for p, _ in labels]), positive=neural_study.mean([v for _, v in labels]),
                choice_days=len(ranked), beats_average=sum(v > 0 for v in ranked),
                vs_uniform_fen=neural_study.mean(ranked))


def opening(days, key):
    picks = [v for day in days if (v := chosen(day, key))]
    return joint_diagnostics.opening(picks)


def analyze(report):
    days, capital = report['days'], report['capital']
    stats = {key: {rule: metrics(days, key, rule, capital) for rule in EXITS} for key in model.MODELS}
    paired = {}
    for key in ('full', 'no_flow', 'no_daily', *model.SEEDS, 'positive', 'blend', 'hit'):
        base = 'matched' if key == 'positive' else 'leader'
        paired[key] = compare(days, key, base, capital)
    monthly = {}
    for month in sorted({d['date'][:7] for d in days}):
        subset = [d for d in days if d['date'].startswith(month)]
        monthly[month] = {key: metrics(subset, key, 'full', capital) for key in ('leader', 'full', 'blend', 'hit')}
    mornings = {key: opening(days, key) for key in ('leader', 'full', 'blend', 'hit')}
    return dict(stats=stats, comparisons=paired, diagnostics=diagnostics(days), monthly=monthly,
                mornings=mornings, permutations=joint_diagnostics.permutations(days),
                bands=joint_diagnostics.bands(days, report['budget']))


def export(report, stream):
    writer = csv.writer(stream)
    writer.writerow(['信号日', '卖出日', '选股规则', '证券', '14:50涨幅', '主模型预测净收益率', '主模型预测盈利概率',
                     '通过复核', '委托状态', '买入股数', '卖出信号', '可执行', '末笔成交', '未卖股数',
                     '动态净损益(分)', '临近截止净损益(分)', '60秒净损益(分)', '5基点净损益(分)',
                     '开盘十分钟触及3%', '09:35前价格(分)', '09:40前价格(分)', '首五分钟量(股)', '次五分钟量(股)',
                     '14:50预测次晨触及概率'])
    for day in report['days']:
        for key in model.MODELS:
            row = chosen(day, key)
            values = [day['date'], day['due'], key]
            if row:
                score = row['scores']
                values.extend([row['code'], row['gain'], score['full'], score['probability'],
                               row['accepted'], row['status'], row['shares']])
            else:
                values.extend([None] * 5 + ['空仓', 0])
            if row and row['shares']:
                signal = row['decision']
                now = signal['path'][-1]['time'] if signal['node'] else '截止退出'
                sale = row['sales']['full']
                values.extend([now, sale['ready'], sale['last'], sale['remaining']])
            else:
                values.extend([None, None, None, 0])
            values.extend(net(day, key, rule) for rule in EXITS[:4])
            if row:
                morning = row['morning']
                values.extend([morning['hit'], *morning['morning_fen'][:2], *morning['morning_shares'][:2]])
            else:
                values.extend([None] * 5)
            writer.writerow([*values, row['scores']['hit'] if row else None])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--csv', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error('请分别指定新的报告和明细文件')
    data = args.panel.read_bytes()
    result = model.walk(json.loads(data))
    result.update(panel_sha256=sha256(data).hexdigest(), **analyze(result))
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.csv.open('x', encoding='utf-8-sig', newline='') as stream:
        export(result, stream)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(result['comparisons']['full'])


if __name__ == '__main__':
    main()
