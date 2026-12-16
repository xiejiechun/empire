"""按首次转弱与逐笔买单复核神经网络卖点，输出中文时间序列。"""
import argparse
import csv
import json
from collections import defaultdict
from hashlib import sha256
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from statistics import fmean

from . import adaptive_study as ledger

POLICIES = ('sequence', 'weak', 'balanced', 'balanced_weak', 'guarded', 'snapshot', 'solo',
            'price_volume', 'cash_only', 'bid_only')


def auc(pairs):
    """Probability that a positive case outranks a negative one. Ties count half."""
    positives = negatives = 0
    credit = 0.
    for _, group in groupby(sorted(pairs), key=itemgetter(0)):
        hits = [hit for _, hit in group]
        yes = sum(hits)
        no = len(hits) - yes
        credit += yes * (negatives + no / 2)
        positives += yes
        negatives += no
    return credit / (positives * negatives) if positives and negatives else None


def mean(values):
    return fmean(values) if values else None


def calibration(events, name):
    available = [v for v in events if v['difference'] is not None]
    pairs = [(v[name]['probability'], v['difference'] > 0) for v in available]
    known = [v for v in available if v['recover'] is not None]
    return dict(total=len(events), known=len(pairs), auc=auc(pairs),
                predicted=mean([p for p, _ in pairs]), observed=mean([hit for _, hit in pairs]),
                brier=mean([(p - hit) ** 2 for p, hit in pairs]),
                benchmark=mean([(v['reference'] - (v['difference'] > 0)) ** 2 for v in available]),
                estimated=mean([v[name]['edge'] for v in available]),
                realized=mean([v['difference'] for v in available]),
                later_known=len(known), recovery=mean([v['recover'] for v in known]))


def diagnostics(rows):
    events = [r['weakness'] for r in rows if r['weakness'] is not None]
    models = {k: calibration(events, k) for k in ('sequence', 'snapshot', 'solo', 'balanced')}
    buckets = []
    for lo, hi in ((0, .4), (.4, .5), (.5, .6), (.6, 1.01)):
        group = [v for v in events if lo <= v['sequence']['probability'] < hi]
        buckets.append(dict(lower=lo, **calibration(group, 'sequence')))
    overlap = {str(seen): calibration([v for v in events if v['seen'] == seen], 'sequence')
               for seen in (True, False)}
    brief = [(v['short']['probability'], v['decline']) for v in events if v['decline'] is not None]
    short = dict(known=len(brief), auc=auc(brief), mean_probability=mean([p for p, _ in brief]),
                 frequency=mean([hit for _, hit in brief]), brier=mean([(p - hit) ** 2 for p, hit in brief]))
    decisions = {}
    for key in POLICIES:
        chosen = [r[key] for r in rows if r[key]['node'] is not None]
        known = [v['difference'] for v in chosen if v['difference'] is not None]
        decisions[key] = dict(triggers=len(chosen), known=len(known), mean=mean(known),
                              improved=sum(x > 0 for x in known),
                              unknown=sum(r[key]['difference'] is None for r in rows))
    return dict(models=models, buckets=buckets, seen=overlap, short=short, decisions=decisions)


def trigger_days(rows):
    changes = defaultdict(list)
    missing = 0
    for row in rows:
        signal = row['guarded']
        if signal['node'] is None:
            continue
        if signal['difference'] is None:
            missing += 1
        else:
            changes[row['date']].append(signal['difference'])
    values = [x for group in changes.values() for x in group]
    daily = [fmean(group) for group in changes.values()]
    return dict(total=len(rows), known=len(values), unknown=missing, improved=sum(x > 0 for x in values),
                per_stock=mean(values), dates=len(daily), positive_dates=sum(x > 0 for x in daily),
                per_date=mean(daily))


def crosscheck(report):
    """Keep each simulated slot once, even when two accounts bought the same stock."""
    rows = report['potential']
    held = {(t['date'], t['code']) for trades in report['trades'].values() for t in trades}
    other = [r for r in rows if (r['date'], r['code']) not in held]
    dates = {t['date'] for t in report['trades']['breadth'] if t['decisions']['guarded']['node'] is not None}
    return dict(all_slots=trigger_days(rows), outside_accounts=trigger_days(other),
                same_dates=trigger_days([r for r in other if r['date'] in dates]))


def analyze(report):
    capital, days, split = report['capital_fen'], report['days'], report['split']
    summary = {}
    for name, trades in report['trades'].items():
        by_period = dict(test=trades, early=[t for t in trades if t['date'] < split],
                         later=[t for t in trades if t['date'] >= split])
        policies = list(trades[0]['exits']) if trades else POLICIES
        summary[name] = {p: {k: ledger.stats(group, k, capital) for k in policies}
                         for p, group in by_period.items()}
        summary[name]['paired'] = {k: ledger.compare_days(days, trades, capital, k)
                                   for k in ('sequence', 'weak', 'balanced', 'guarded')}
        summary[name]['matched'] = {k: ledger.compare_days(days, trades, capital, 'guarded', baseline=k)
                                    for k in ('price_volume', 'cash_only', 'bid_only')}
    return dict(summary=summary, diagnostics=diagnostics(report['potential']), crosscheck=crosscheck(report))


def export(report, stream):
    writer = csv.writer(stream)
    writer.writerow(['买入规则', '模型', '买入日', '卖出日', '股票', '股数', '判断时间', '预计改善', '改善概率',
                     '预计三分钟买一跌幅', '三分钟下跌概率', '动作', '最早执行', '最后成交', '未卖股数',
                     '净损益(分)', '强制退出损益(分)', '相对改善(分)'])
    for name, trades in report['trades'].items():
        for trade in trades:
            base = trade['exits']['force']['net_fen']
            for key in POLICIES:
                exit_result = trade['exits'][key]
                net = exit_result['net_fen']
                delta = net - base if net is not None and base is not None else None
                path = trade['decisions'][key]['path']
                for i, point in enumerate(path):
                    action = ['继续观察' if point['edge'] is not None else '数据不足'] + [None] * 6
                    if i == len(path) - 1:
                        action = [exit_result[k] for k in ('reason', 'ready', 'last', 'remaining')]
                        action.extend([net, base, delta])
                    writer.writerow([name, key, trade['date'], trade['due'], trade['code'], trade['buy']['shares'],
                                     point['time'], point['edge'], point['probability'], point.get('move'),
                                     point.get('decline'), *action])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--csv', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error('请指定两个新文件')
    body = args.report.read_bytes()
    report = json.loads(body)
    result = analyze(report)
    result['replay_sha256'] = sha256(body).hexdigest()
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.csv.open('x', encoding='utf-8-sig', newline='') as stream:
        export(report, stream)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(result['summary']['breadth']['test']['sequence'])
