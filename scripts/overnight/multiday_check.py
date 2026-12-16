"""复核多日匹配的实际相似程度，导出主规则每日目标和模拟成交。"""
import argparse
import csv
import json
from collections import Counter, defaultdict, deque
from hashlib import sha256
from math import dist, sqrt
from pathlib import Path

from . import multiday, paths
from .path_outcomes import mean_known

STAGES = ('price', 'daily', 'size', 'profile')


def profile(row, prior, library):
    bars = row['bars']
    daily = tuple(p / row['reference_fen'] for bar in bars[1:] for p in bar[:4])
    frames = [library[d][row['code']] for d in prior] + [row]
    prices, sizes, volumes = [], [], []
    for frame, bar in zip(frames, bars, strict=True):
        prices.append(tuple(p / bar[3] for p in frame['prices']))
        amounts = frame['volumes']
        sizes.append(amounts[-1] / row['typical_shares'])
        volumes.append(tuple((v - u) / amounts[-1] for u, v in zip((0, *amounts[:-1]), amounts, strict=True)))
    # Compare the most recent day first to discard distant pairs early.
    return prices[::-1], daily, sizes, volumes


def depth(a, b):
    prices, daily, sizes, volumes = a
    other_prices, other_daily, other_sizes, other_volumes = b
    for x, y in zip(prices, other_prices, strict=True):
        if dist(x, y) > 0.02 * sqrt(len(x)) + 1e-12:
            return 0
    if dist(daily, other_daily) > 0.05 * sqrt(len(daily)) + 1e-12:
        return 1
    if any(not 0.5 <= x / y <= 2 for x, y in zip(sizes, other_sizes, strict=True)):
        return 2
    for a_day, b_day in zip(volumes, other_volumes, strict=True):
        if sum(abs(x - y) for x, y in zip(a_day, b_day, strict=True)) > 0.6 + 1e-12:
            return 3
    return 4


def compare(row, current, history, labels):
    code = row['code']
    similar, positive = set(), set()
    stages = {}
    for group in history:
        for past in group['all']:
            if past.code == code:
                continue
            level = depth(current, group['profiles'][past.code])
            if level:
                stages[past.date, past.code] = level
            if level == len(STAGES):
                similar.add(past.date)
                if labels[past.date, past.code]:
                    positive.add(past.date)
    return stages, len(similar), len(positive)


def audit(history_report, result):
    history = deque(maxlen=paths.WINDOW)
    library, samples = history_report['library'], history_report['samples']
    settings = result['settings']
    budget = settings['capital'] * 100 // settings['count']
    target = result['target']
    labels, details, windows = {}, [], Counter()
    positive = defaultdict(list)
    if len(samples) != len(result['signals']) + paths.WINDOW:
        raise ValueError('回测区间和历史样本不一致')
    for i, sample in enumerate(samples):
        day = sample['date']
        profiles, examples = {}, []
        if i >= paths.WINDOW:
            signal = result['signals'][i - paths.WINDOW]
            if day != signal['date'] or sample['due'] != signal['due']:
                raise ValueError('信号日期不一致')
        for row in sample['records']:
            code = row['code']
            profiles[code] = profile(row, sample['prior'], library)
            features = multiday.vectors(row, sample['prior'], library)
            examples.append(paths.Example(day, code, features, paths.slot_return(row, budget)))
            labels[day, code] = multiday.outcome(row, target)
            if i < paths.WINDOW:
                continue
            stages, days, hits = compare(row, profiles[code], history, labels)
            windows[days] += 1
            positive[hits].append(labels[day, code])
            if code not in signal['passed']['joint']:
                continue
            score = multiday.forecast(row, history, labels, 2, features[2])
            if not score or not multiday.rank([score]):
                raise ValueError('入选条件与原回测不一致')
            matches = score['matches']
            levels = [stages.get((m['date'], m['code']), 0) for m in matches]
            strict_hits = sum(m['hit'] and level == len(STAGES) for m, level in zip(matches, levels, strict=True))
            details.append(dict(date=day, code=code, hits=score['hits'], outcome=labels[day, code],
                                levels=levels, strict_hits=strict_hits))
        history.append(dict(all=examples, profiles=profiles))
    distribution = {}
    for threshold in (4, 5, 6):
        rows = [r for r in details if r['hits'] >= threshold]
        counts = Counter(r['date'] for r in rows)
        distribution[threshold] = dict(total=len(rows), days=len(counts), maximum=max(counts.values(), default=0),
                                       actual=mean_known(r['outcome'] for r in rows))
    stages = {name: sum(v >= k for r in details for v in r['levels']) for k, name in enumerate(STAGES, 1)}
    positives = {n: dict(total=len(values), actual=mean_known(values)) for n, values in positive.items()}
    return dict(days_with_matches=dict(windows), days_with_positive_matches=positives,
                thresholds=distribution, matched_pairs=stages, strict_hits=dict(Counter(r['strict_hits'] for r in details)),
                details=details)


def write_daily(output, result, details):
    trades = {t['date']: t for t in result['accounts'][multiday.PRIMARY]['trades']}
    observations = {(r['date'], r['code']): r for r in details}
    rows = []
    for signal in result['signals']:
        day = signal['date']
        observed = signal['counts']['joint']
        fields = [day, signal['complete'], observed['scored'], observed['passed']]
        picks = signal['frozen']['joint']
        if not picks:
            rows.append(fields + [''] * 11 + ['无目标'])
            continue
        pick, = picks
        code = pick['code']
        row = observations[day, code]
        check = signal['checks'][code]
        trade = trades.get(day, {})
        buy = trade.get('buy')
        sales = trade.get('sales', [])
        status = trade.get('status', check['reason'])
        status = {'sold': '已卖清', 'over_limit': '超过限价', 'queue_unknown': '同价排队未计成交'}.get(status, status)
        net = trade.get('net_fen')
        rows.append(fields + [code, pick['hits'], row['strict_hits'], '通过' if check['accepted'] else check['reason'],
                              buy['shares'] if buy else 0, buy['levels_fen'][0][0] / 100 if buy else '',
                              signal['due'], {True: '是', False: '否', None: '未知'}[row['outcome']],
                              sales[-1]['time'] if sales else '', trade.get('remaining', 0),
                              f'{net / 100:.2f}' if net is not None else '', status])
    with output.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['信号日', '可比较数', '可评分数', '自然过关数', '14:50唯一目标', '八例中达标数',
                         '其中严格相似且达标数', '14:57:40复核', '模拟买入股数', '买入价(元)', '次一交易日',
                         f"次日开盘十分钟触及{result['target']}%", '最后卖出时间', '未卖股数', '扣费损益(元)', '状态'])
        writer.writerows(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', type=Path)
    parser.add_argument('result', type=Path)
    parser.add_argument('--daily', type=Path, required=True)
    args = parser.parse_args()
    history = args.history.read_bytes()
    result = json.loads(args.result.read_bytes())
    if result['primary'] != multiday.PRIMARY or sha256(history).hexdigest() != result['report_sha256']:
        parser.error('请使用匹配的多日历史和回测报告')
    if args.daily.exists():
        parser.error('请指定新的每日名单文件')
    report = audit(json.loads(history), result)
    write_daily(args.daily, result, report.pop('details'))
    print(json.dumps(report, ensure_ascii=False, indent=2))
