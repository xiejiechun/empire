"""在两期、两个股票池复核形态和量能，拆分固定预算与连续账户差异。"""
import argparse
import json
from collections import defaultdict
from hashlib import sha256
from math import prod
from pathlib import Path
from random import Random
from statistics import quantiles

from . import candle_study, cohorts, setups

BLOCK = 5
SEED = 20261214
DRAWS = 10_000
COMPARISONS = (('morning', 'gain'), ('reset', 'morning'))


def observations(samples):
    groups = defaultdict(list)
    for sample in samples:
        rows = [r for r in sample['records'] if r['daily']
                and 107 * r['reference_fen'] <= r['price_fen'] * 100 < 109 * r['reference_fen']]
        strong = [r for r in rows if r['daily']['morning']]
        groups['all'].extend(rows)
        groups['morning'].extend(strong)
        groups['other'].extend(r for r in rows if not r['daily']['morning'])
        for row in strong:
            key = 'reset' if setups.conditions(row)['reset'] else 'other_strong'
            groups[key].append(row)
        if rows:
            groups['leader'].append(min(rows, key=lambda r: (-r['gain'], r['code'])))
        if strong:
            pick = min(strong, key=lambda r: (-r['gain'], r['code']))
            groups['strong_leader'].append(pick)
            if setups.conditions(pick)['reset']:
                groups['reset_leader'].append(pick)
    keys = ('all', 'morning', 'other', 'reset', 'other_strong', 'leader', 'strong_leader', 'reset_leader')
    return {key: candle_study.describe(groups[key]) for key in keys}


def factors(report, name):
    account = report['accounts'][name + '_0955_base']
    nav = report['settings']['capital'] * 100
    changes = []
    for point, sample in zip(account['equity'], report['samples'], strict=True):
        if point['date'] != sample['due']:
            raise ValueError('结算日期错位')
        changes.append(point['equity_fen'] / nav)
        nav = point['equity_fen']
    return changes


def paired_blocks(left, right):
    n = len(left)
    if n != len(right) or n < BLOCK:
        raise ValueError('配对序列缺少交易日')
    rng = Random(SEED)
    count, tail = divmod(n, BLOCK)
    blocks = []
    for series in (left, right):
        wrap = series + series[:BLOCK - 1]
        blocks.append([prod(wrap[i:i + BLOCK]) for i in range(n)])
    deltas = []
    for _ in range(DRAWS):
        indices = [rng.randrange(n) for _ in range(count)]
        last = rng.randrange(n) if tail else 0
        a, b = (prod(v[i] for i in indices) for v in blocks)
        for i in range(last, last + tail):
            a *= left[i % n]
            b *= right[i % n]
        deltas.append(a - b)
    bounds = quantiles(deltas, n=40, method='inclusive')
    return dict(delta=prod(left) - prod(right), low=bounds[0], high=bounds[-1],
                nonpositive=sum(d <= 0 for d in deltas) / DRAWS)


def account_checks(report):
    fixed = {m: cohorts.fixed_slots(report, 1, model=m) for m in setups.MODELS}
    comparisons = {f'{a}_minus_{b}': paired_blocks(factors(report, a), factors(report, b))
                   for a, b in COMPARISONS}
    return dict(fixed=fixed, comparisons=comparisons)


def validate(earlier, original, check):
    if not earlier['observe_only'] or (earlier.get('rank_start'), earlier.get('rank_end')) != (121, 360):
        raise ValueError('需要第 121 至 360 名的早期观察')
    if (original['observe_only'] or check['observe_only'] or original['settings'] != check['settings']
            or original['split'] != check['split'] or original['gain'] != 7 or check['gain'] != 7
            or check.get('reference_hashes') != [original['report_sha256'], original.get('combined_sha256')]):
        raise ValueError('两池来源、分段或设置不一致')
    if earlier['samples'][-1]['due'] > original['samples'][0]['date']:
        raise ValueError('早期信号日和后期重叠')
    for report in (earlier, original, check):
        previous = None
        for sample in report['samples']:
            if not sample['history_end'] < sample['date'] < sample['due'] or (
                    previous and sample['date'] != previous):
                raise ValueError('日 K 或次日日期错位')
            previous = sample['due']
    for a, b in zip(original['samples'], check['samples'], strict=True):
        if (a['date'], a['due']) != (b['date'], b['due']):
            raise ValueError('两池信号日不一致')
        if set(b['pool']).intersection(r['code'] for r in a['records']):
            raise ValueError('同日候选池重叠')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('earlier', type=Path)
    parser.add_argument('original', type=Path)
    parser.add_argument('check', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    files = [p.read_bytes() for p in (args.earlier, args.original, args.check)]
    earlier, original, check = [json.loads(data) for data in files]
    validate(earlier, original, check)
    result = dict(inputs_sha256=[sha256(data).hexdigest() for data in files],
                  block=BLOCK, draws=DRAWS, seed=SEED,
                  earlier=observations(earlier['samples']), recent=observations(original['samples']),
                  original=account_checks(original), check=account_checks(check))
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(args.output)


if __name__ == '__main__':
    main()
