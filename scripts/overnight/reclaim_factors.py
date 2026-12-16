"""对早盘回落股票分层比较午后价格、成交股数和历史位置。"""
import argparse
import json
from pathlib import Path

from . import local_factors, multiday, paths, shape_factors
from .reclaim_panel import PLAN
from .replay import PATH_CLOCKS

FACTORS = ('half', 'up_volume', 'more', 'below')


def features(row):
    price, volume = row['prices'], row['volumes']
    if (len(price) != len(PATH_CLOCKS) or len(volume) != len(price) or price[-1] != row['price_fen']
            or row['price_fen'] >= row['upper_fen'] or any(a > b for a, b in zip(volume, volume[1:]))):
        raise ValueError('14:50 量价路径或限价条件不符')
    high, midday = max(price[:24]), price[23]
    if high * 100 < row['reference_fen'] * 102 or midday * 100 > high * 99:
        raise ValueError('样本未满足早盘冲高回落')
    total = volume[-1] - volume[24]
    rising = sum(volume[i] - volume[i - 1] for i in range(25, len(volume)) if price[i] > price[i - 1])
    values = row['shape']['values']
    if total != values['pm_shares']:
        raise ValueError('午后同钟量口径不一致')
    position = values['position20']
    flags = dict(half=price[-1] * 2 >= high + midday,
                 up_volume=100 * rising >= 55 * total if total else None,
                 more=total > values['pm_shares5'], below=position <= 1 if position is not None else None)
    return dict(flags=flags, recovered=(price[-1] - midday) / (high - midday),
                up_fraction=rising / total if total else None, high=high, midday=midday)


def prepare(panel):
    for samples in panel['groups'].values():
        for sample in samples:
            for row in sample['records']:
                row['reclaim'] = features(row)
                row['shape']['flags'].update(row['reclaim']['flags'])


def describe(rows, budget):
    summary = shape_factors.describe(rows, budget)
    summary['attribution'] = {}
    for name, label in (('hit', True), ('miss', False), ('unknown', None)):
        subset = [r for r in rows if multiday.outcome(r, 3) is label]
        profits = [r['net_fen'] for r in subset if r['net_fen'] is not None]
        summary['attribution'][name] = dict(
            n=len(subset), closed=len(profits), unsold=sum(r['remaining'] > 0 for r in subset),
            wins=sum(v > 0 for v in profits), losses=sum(v < 0 for v in profits),
            closed_profit_fen=sum(profits))
    return summary


def analyze(samples, budget):
    rows = [r for s in samples for r in s['records']]
    result = dict(baseline=describe(rows, budget), factors={})
    for key in FACTORS:
        matched = local_factors.matched(samples, key, budget)
        intervals = shape_factors.block_intervals([s['date'] for s in samples], matched['daily'])
        for metric, bounds in zip(('hit_delta', 'slot_delta'), intervals, strict=True):
            matched[metric] = dict(mean=matched[metric]['mean'], block95=bounds)
        yes = [r for r in rows if r['reclaim']['flags'][key] is True]
        no = [r for r in rows if r['reclaim']['flags'][key] is False]
        result['factors'][key] = dict(yes=describe(yes, budget), no=describe(no, budget), matched=matched,
                                      unknown=len(rows) - len(yes) - len(no))
    return result


def study(panel):
    if panel['primary'] != 'reclaim_panel' or local_factors.digest(PLAN) != panel['audit']['hypotheses']:
        raise ValueError('样本或登记不符')
    prepare(panel)
    budget = panel['settings']['capital'] * 100 // panel['settings']['count']
    results = {}
    for pool, samples in panel['groups'].items():
        selected = samples[paths.WINDOW:]
        sections = dict(full=selected, early=[s for s in selected if s['date'] < panel['split']],
                        later=[s for s in selected if s['date'] >= panel['split']])
        results[pool] = {k: analyze(ss, budget) for k, ss in sections.items()}
    return dict(primary='reclaim_factors', results=results, hypotheses=panel['audit']['hypotheses'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('输出已存在')
    data = study(json.loads(args.panel.read_bytes()))
    data['panel_sha256'] = local_factors.digest(args.panel)
    local_factors.write(args.output, data)
    for key, result in data['results'].items():
        print(key, result['full']['baseline']['attribution'])
