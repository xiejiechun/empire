"""在两个不重叠时期比较日 K 与分时对次日价格、量能和冲高概率的解释力。"""
import argparse
import json
from collections import defaultdict, deque
from hashlib import sha256
from math import log2, sqrt
from pathlib import Path
from statistics import fmean

from . import candles, cohorts, paths
from .path_outcomes import mean_known
from .replay import board

METHODS = ('intraday', 'daily', 'joint')
GROUPS = (*candles.MODELS[1:], 'positive5', 'active5', 'upper_wick', 'lower_wick')


def conditions(daily):
    flags = {key: daily[key] for key in candles.MODELS[1:]}
    flags.update(positive5=daily['gain5'] > 0, active5=daily['recent_volume'] >= 1)
    for name in ('upper_wick', 'lower_wick'):
        fraction = daily[name]
        flags[name] = fraction >= 0.5 if fraction is not None else None
    return flags


def daily_vector(row, bars):
    price_unit = 0.05 * sqrt(4 * len(bars))
    volume_unit = sqrt(len(bars))
    daily = []
    for opening, high, low, close, volume in bars:
        for price in (opening, high, low, close):
            daily.append((price / row['reference_fen'] - 1) / price_unit)
        daily.append(log2(volume / row['typical_shares']) / volume_unit)
    return tuple(daily)


def vectors(row):
    intraday = paths.vectors(row)[1]
    daily = daily_vector(row, row['daily']['bars'])
    return intraday, daily, (*intraday, *daily)


def predictions(samples):
    history = deque(maxlen=paths.WINDOW)
    labels, forecasts = {}, []
    total = 0
    for sample in samples:
        day = sample['date']
        current = defaultdict(list)
        for row in sample['records']:
            if not row['daily']:
                continue
            features = vectors(row)
            key = row['band']
            current[key].append(paths.Example(day, row['code'], features, None))
            if len(history) < paths.WINDOW:
                continue
            total += 1
            votes = {name: cohorts.hit_vote(row, history, labels, mode, vector=features[mode])
                     for mode, name in enumerate(METHODS)}
            if not all(votes.values()):
                continue
            prior = [labels[e.date, e.code] for groups in history for e in groups.get(key, ())]
            base = mean_known(prior)['mean']
            forecasts.append(dict(date=day, code=row['code'], band=key, hit=row['hit'], base=base, **votes))
        # Each D signal becomes a historical example only after its next morning.
        history.append(current)
        labels.update({(day, r['code']): r['hit'] for r in sample['records']})
    known = [f for f in forecasts if f['hit'] is not None]
    brier = {}
    if known:
        brier['base'] = fmean((f['base'] - f['hit']) ** 2 for f in known)
        for name in METHODS:
            brier[name] = fmean((f[name]['rate'] - f['hit']) ** 2 for f in known)
    return dict(total=total, scored=len(forecasts), known=len(known), brier=brier, forecasts=forecasts)


def price_change(row, index):
    ref, price = row['next_reference_fen'], row['morning_fen'][index]
    return price / ref - 1 if ref and price else None


def describe(rows):
    changes, volumes = [], []
    for i in range(6):
        changes.append(mean_known(price_change(row, i) for row in rows))
        volumes.append(mean_known(row['morning_shares'][i] / row['typical_shares']
                                  if row['morning_shares'][i] is not None else None for row in rows))
    return dict(n=len(rows), hit=mean_known(r['hit'] for r in rows), change=changes, volume=volumes)


def matched(samples, key, by_board):
    results = {}
    for s in samples:
        groups = defaultdict(lambda: ([], []))
        for row in s['records']:
            if not row['daily']:
                continue
            flag = conditions(row['daily'])[key]
            if flag is None:
                continue
            code = row['code']
            cell = (row['band'], code[-2:], board(code)) if by_board else row['band']
            groups[cell][flag].append(row)
        deltas = []
        for left, right in groups.values():
            if not left or not right:
                continue
            pairs = left + right
            if any(r['hit'] is None or price_change(r, 4) is None for r in pairs):
                continue
            hit = fmean(r['hit'] for r in right) - fmean(r['hit'] for r in left)
            change = fmean(price_change(r, 4) for r in right) - fmean(price_change(r, 4) for r in left)
            deltas.append((hit, change))
        if deltas:
            results[s['date']] = dict(groups=len(deltas), hit=fmean(x for x, _ in deltas),
                                      change=fmean(x for _, x in deltas))
    return dict(days=len(results), hit=mean_known(x['hit'] for x in results.values())['mean'],
                change=mean_known(x['change'] for x in results.values())['mean'],
                wins=sum(x['change'] > 0 for x in results.values()), dates=results)


def compare_period(samples):
    rows = [r for s in samples for r in s['records']]
    bands = {key: describe([r for r in rows if r['band'] == key]) for key in paths.BANDS[-3:]}
    groups = {}
    for key in GROUPS:
        sides = ([], [])
        for row in rows:
            if row['daily']:
                flag = conditions(row['daily'])[key]
                if flag is not None:
                    sides[flag].append(row)
        groups[key] = dict(yes=describe(sides[1]), no=describe(sides[0]),
                           matched=matched(samples, key, False), board=matched(samples, key, True))
    return dict(start=samples[0]['date'], end=samples[-1]['date'], days=len(samples), n=len(rows),
                complete=sum(r['daily'] is not None for r in rows), bands=bands,
                groups=groups, prediction=predictions(samples))


def compare(earlier, recent):
    if not earlier['observe_only'] or recent['observe_only']:
        raise ValueError('先输入早期观察报告，再输入有交易规则的模拟报告')
    left, right = earlier['samples'], recent['samples']
    if not left or not right or left[-1]['due'] > right[0]['date']:
        raise ValueError('两段信号日必须分离且时间有序')
    for samples in (left, right):
        previous = None
        for s in samples:
            if not s['history_end'] < s['date'] < s['due'] or (previous and s['date'] != previous):
                raise ValueError('信号日、日 K 截止日与结果日期不一致')
            previous = s['due']
    common = [dict(s, records=[r for r in s['records'] if r['price_fen'] * 100 < 109 * r['reference_fen']])
              for s in right]
    return dict(early=compare_period(left), recent=compare_period(common), full=compare_period(right))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('earlier', type=Path)
    parser.add_argument('recent', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    files = [p.read_bytes() for p in (args.earlier, args.recent)]
    result = compare(*(json.loads(b) for b in files))
    result['inputs_sha256'] = [sha256(b).hexdigest() for b in files]
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(args.output)


if __name__ == '__main__':
    main()
