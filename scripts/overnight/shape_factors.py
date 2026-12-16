"""先对全候选进行单因子配对，按交易日移动块估计不确定性。"""
import argparse
import json
from collections import Counter
from pathlib import Path
from random import Random
from statistics import fmean

from . import local_factors, local_shapes, multiday, paths
from .path_outcomes import mean_known
from .shape_panel import PLAN

FACTORS = (*local_shapes.FACTORS, 'pm_strength')


def describe(rows, budget):
    result = local_factors.describe(rows, budget)
    result['first_snapshot_higher'] = result.pop('high_open')
    result['first_snapshot_gap'] = result.pop('open_gap')
    pairs = [(r['open_fen'], r['next_reference_fen']) for r in rows if r['open_fen'] and r['next_reference_fen']]
    result.update(high_open=mean_known(p > ref for p, ref in pairs),
                  open_gap=mean_known(p / ref - 1 for p, ref in pairs),
                  first_hit_minute=dict(sorted(Counter(r['first_hit_time'][:5] for r in rows
                                                        if r['first_hit_time']).items())),
                  peak_minute=dict(sorted(Counter(r['peak_time'][:5] for r in rows if r['peak_time']).items())),
                  accepted=sum(r['check']['accepted'] for r in rows),
                  bought=sum(r['value_fen'] is not None for r in rows),
                  unsold=sum(r['remaining'] > 0 for r in rows))
    return result


def block_intervals(dates, daily):
    # A missing matched cell must not compress the gap between adjacent trading weeks.
    rng = Random(20261215)
    n = len(dates)
    width = min(5, n)
    estimates = [[], []]
    if not daily:
        return [None, None]
    for _ in range(2000):
        draw = []
        while len(draw) < n:
            start = rng.randrange(n - width + 1)
            draw.extend(dates[start:start + width])
        values = [daily[d] for d in draw[:n] if d in daily]
        if values:
            for out, values_for_metric in zip(estimates, zip(*values, strict=True), strict=True):
                out.append(fmean(values_for_metric))
    return [[sorted(v)[int(p * (len(v) - 1))] for p in (.025, .975)] for v in estimates]


def analyze(samples, budget):
    rows = [r for s in samples for r in s['records']]
    dates = [s['date'] for s in samples]
    result = dict(baseline=describe(rows, budget), factors={})
    for key in FACTORS:
        paired = local_factors.matched(samples, key, budget)
        intervals = block_intervals(dates, paired['daily'])
        for name, ci in zip(('hit_delta', 'slot_delta'), intervals, strict=True):
            paired[name] = dict(mean=paired[name]['mean'], block95=ci)
        flags = [r['shape']['flags'][key] for r in rows]
        yes = [r for r, ok in zip(rows, flags, strict=True) if ok is True]
        no = [r for r, ok in zip(rows, flags, strict=True) if ok is False]
        counts = Counter(sum(r['shape']['flags'][key] is True for r in s['records']) for s in samples)
        result['factors'][key] = dict(yes=describe(yes, budget), no=describe(no, budget),
                                      unknown=flags.count(None), matched=paired, counts=dict(counts))
    # Reverse conditioning: among hits and misses, how often was each signal present?
    result['reverse'] = {}
    for flag, group in ((True, 'hit'), (False, 'miss'), (None, 'unknown')):
        selected = [r for r in rows if multiday.outcome(r, 3) is flag]
        rates = {key: mean_known(r['shape']['flags'][key] for r in selected) for key in FACTORS}
        result['reverse'][group] = dict(stats=describe(selected, budget), prevalence=rates)
    return result


def study(report):
    if report['primary'] != 'shape_panel' or local_factors.digest(PLAN) != report['audit']['hypotheses']:
        raise ValueError('输入类型或预登记版本不匹配')
    budget = report['settings']['capital'] * 100 // report['settings']['count']
    results = {}
    for pool, samples in report['groups'].items():
        selected = samples[paths.WINDOW:]
        sections = dict(full=selected, early=[s for s in selected if s['date'] < report['split']],
                        later=[s for s in selected if s['date'] >= report['split']])
        results[pool] = {k: analyze(ss, budget) for k, ss in sections.items()}
    return dict(primary='shape_factors', results=results, hypotheses=report['audit']['hypotheses'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('请指定新的输出文件')
    data = study(json.loads(args.panel.read_bytes()))
    data['panel_sha256'] = local_factors.digest(args.panel)
    local_factors.write(args.output, data)
    for name, result in data['results'].items():
        print(name, result['full']['baseline']['targets'])
