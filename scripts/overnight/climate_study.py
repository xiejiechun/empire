"""核对合并池的上涨占比规则，导出逐日目标，比较同时检验多条规则时的结果。"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from random import Random
from statistics import fmean

from . import cohorts, path_outcomes, setup_study, transfer
from .replay import board

DRAWS = 10_000
SEED = 20261215


def verify(result, previous):
    for model in ('morning', 'below'):
        for case in ('base', 'slip'):
            name = f'{model}_0955_{case}'
            current = json.loads(json.dumps(result['accounts'][name], default=str))
            if current != previous['accounts'][name]:
                raise ValueError(f'{name} 委托、成交或逐日权益与前次回放不同')
    keys = ('status', 'remaining', 'value_fen', 'net_fen', 'morning_fen', 'morning_shares',
            'next_reference_fen', 'hit')
    for new, old in zip(result['samples'], previous['samples'], strict=True):
        for a, b in zip(new['records'], old['records'], strict=True):
            if a['code'] != b['code'] or any(a[k] != b[k] for k in keys):
                raise ValueError(f'{new["date"]} {a["code"]} 次日分时或固定名额结果变化')


def random_subsets(profits, selected, *, draws=DRAWS):
    """Compare fixed slots without assigning zero to any unsold position."""
    rng = Random(SEED)
    population = list(profits)
    unresolved = {day for day, value in profits.items() if value is None}
    missing = selected & unresolved
    known_sum = sum(profits[d] for d in selected - missing)
    better = unknown = 0
    for _ in range(draws):
        subset = set(rng.sample(population, len(selected)))
        if subset & unresolved != missing:
            unknown += 1
        else:
            # Identical unknown positions cancel in the paired difference.
            better += sum(profits[d] for d in subset - missing) >= known_sum
    return dict(total=len(population), kept=len(selected), draws=draws, unknown=unknown,
                at_least=better, lower=better / draws, upper=(better + unknown) / draws)


def random_check(report, model):
    profits, selected = {}, set()
    for sample, signal in zip(report['samples'], report['signals'], strict=True):
        if signal['picks']['morning']:
            code = signal['picks']['morning'][0]['code']
            row = next(r for r in sample['records'] if r['code'] == code)
            if row['value_fen'] is not None:
                profits[sample['date']] = row['net_fen']
                if signal['picks'][model]:
                    selected.add(sample['date'])
    return random_subsets(profits, selected)


def observations(samples, conditions):
    groups = {key: [] for key in ('all', 'climate', 'other', 'steady', 'unsteady', 'early_only', 'later')}
    for sample, state in zip(samples, conditions, strict=True):
        if sample['date'] != state['date']:
            raise ValueError('候选与市场日期错位')
        for row in sample['records']:
            if 'steady' not in row:
                continue
            groups['all'].append(row)
            groups['climate' if state['flags']['climate'] else 'other'].append(row)
            groups['steady' if row['steady'] else 'unsteady'].append(row)
            if not row['steady']:
                groups['early_only' if row['setup']['early'] else 'later'].append(row)
    return {name: path_outcomes.describe(rows) for name, rows in groups.items()}


def gain_band(row):
    price, reference = row['price_fen'] * 100, row['reference_fen']
    if price < 109 * reference:
        return '7-9'
    return '9-10' if price < 110 * reference else '10+'


def outcomes(row):
    price, reference = row['morning_fen'][4], row['next_reference_fen']
    change = price / reference - 1 if price and reference else None
    net = row['net_fen'] if row['accepted'] and row['value_fen'] is not None else 0
    return dict(hit=row['hit'], change=change, net_fen=net)


def matched(results):
    bands = defaultdict(list)
    daily = []
    for samples in zip(*(r['samples'] for r in results.values()), strict=True):
        day = samples[0]['date']
        strata = defaultdict(lambda: ([], []))
        for sample in samples:
            if sample['date'] != day:
                raise ValueError('跨池配对日期不一致')
            for row in sample['records']:
                if 'steady' not in row:
                    continue
                band = gain_band(row)
                bands[band].append(row)
                if row['setup']['early']:
                    code = row['code']
                    strata[code[-2:], board(code), band][row['steady']].append(outcomes(row))
        pairs = []
        for key, (weak, steady) in sorted(strata.items()):
            if not weak or not steady:
                continue
            delta = {}
            for metric in ('hit', 'change', 'net_fen'):
                if any(row[metric] is None for row in weak + steady):
                    delta[metric] = None
                else:
                    delta[metric] = fmean(r[metric] for r in steady) - fmean(r[metric] for r in weak)
            pairs.append(dict(stratum=key, weak=len(weak), steady=len(steady), delta=delta))
        if pairs:
            means = {key: path_outcomes.mean_known(p['delta'][key] for p in pairs)['mean']
                     for key in ('hit', 'change', 'net_fen')}
            daily.append(dict(date=day, pairs=pairs, means=means))
    summary = {key: path_outcomes.mean_known(s['means'][key] for s in daily)
               for key in ('hit', 'change', 'net_fen')}
    return dict(bands={key: path_outcomes.describe(rows) for key, rows in bands.items()},
                daily=daily, summary=summary)


def analyze(report, conditions, models, early):
    capital = report['settings']['capital']
    stats = {}
    for key, account in report['accounts'].items():
        summary = transfer.summary(account, report['signals'], capital * 100, report['split'])
        summary['full'].update(cohorts.concentration(account, report['signals'], capital))
        stats[key] = summary
    report['stats'] = stats
    report['fixed'] = {model: cohorts.fixed_slots(report, 1, model=model) for model in models}
    report['observations'] = observations(report['samples'], conditions)
    report['daily_counts'] = dict(Counter(r['daily_status'] for s in report['samples'] for r in s['records']))
    report['early_exit'] = {}
    for model in early:
        account = report['accounts'][model + '_confirmed_base']
        triggered = [t for t in account['trades'] if t.get('exit_reason') == 'pullback']
        report['early_exit'][model] = cohorts.paired_exits(dict(trades=triggered))
    baseline = setup_study.factors(report, 'morning')
    report['comparisons'] = {}
    for model in ('climate', 'steady', 'below'):
        paired = setup_study.paired_blocks(setup_study.factors(report, model), baseline)
        report['comparisons'][model] = dict(paired=paired, random=random_check(report, model))


def maximum_check(series, benchmark, *, draws=DRAWS):
    """Centered circular block bootstrap of the largest mean daily excess across all filters."""
    n = len(benchmark)
    block = setup_study.BLOCK
    if n < block or not series:
        raise ValueError('缺少配对交易日或待比较账户')
    count, tail = divmod(n, block)
    means, blocks = {}, []
    for model, curve in series.items():
        changes = [x - y for x, y in zip(curve, benchmark, strict=True)]
        means[model] = fmean(changes)
        centered = [v - means[model] for v in changes] * 2
        full = [sum(centered[i:i + block]) for i in range(n)]
        last = [sum(centered[i:i + tail]) for i in range(n)]
        blocks.append((full, last))
    rng = Random(SEED)
    observed = max(means.values())
    above = 0
    for _ in range(draws):
        indices = [rng.randrange(n) for _ in range(count)]
        start = rng.randrange(n)
        peak = max((sum(full[i] for i in indices) + last[start]) / n for full, last in blocks)
        above += peak >= observed
    return dict(means=means, draws=draws, at_least=above, fraction=above / draws)


def daily_rows(report):
    joint = report['joint']
    account = joint['accounts']['breadth_0955_base']
    trades = {t['date']: t for t in account['trades']}
    if len(trades) != len(account['trades']):
        raise ValueError('合并池单日重复申报')
    joint['samples'] = []
    result = []
    pools = [g['samples'] for g in report['groups'].values()]
    for signal, state, equity, *samples in zip(joint['signals'], report['conditions'], account['equity'],
                                                *pools, strict=True):
        day, due = signal['date'], equity['date']
        if state['date'] != day or any(s['date'] != day or s['due'] != due for s in samples):
            raise ValueError('逐日明细的信号与结算错位')
        rows = [r for s in samples for r in s['records']]
        joint['samples'].append(dict(date=day, due=due, records=rows))
        strong = [r for r in rows if r['daily'] and r['prices'][0] * 100 >= 103 * r['reference_fen']
                  and r['upper_fen'] > r['price_fen'] and r['price_fen'] * 100 >= 107 * r['reference_fen']]
        leader = sorted(strong, key=lambda r: (-r['gain'], r['code']))[:1]
        active = state['known'] >= 100 and state['rising'] * 100 >= 35 * state['known']
        expected = [r['code'] for r in leader if active]
        if expected != [r['code'] for r in signal['frozen']['breadth']]:
            raise ValueError(f'{day} 上涨占比或第一名复算不一致')
        code = expected[0] if expected else ''
        check = signal['checks'].get(code, {})
        trade = trades.get(day, {})
        if (bool(trade) != bool(check.get('accepted')) or
                trade and (trade['code'] != code or trade['due'] != due)):
            raise ValueError(f'{day} 复核与申报不符')
        buy = trade.get('buy') or {}
        sales = trade.get('sales', [])
        if any(sale['time'] >= '10:00:00' for sale in sales):
            raise ValueError(f'{day} 卖出超过时间限制')
        status = trade.get('status') or check.get('reason') or ('空仓' if active else '上涨占比不足')
        result.append([day, due, state['rising'], state['known'], len(strong), code,
                       round(leader[0]['gain'] * 100, 4) if code else '', check.get('time', ''),
                       check.get('indicative_fen'), trade.get('auction', {}).get('submit', ''),
                       trade.get('auction', {}).get('limit_fen'), buy.get('time', ''),
                       buy.get('shares', 0), buy.get('value_fen'), sales[-1]['time'] if sales else '',
                       trade.get('remaining', 0), status, trade.get('net_fen'), equity['equity_fen']])
    return result


def audit(report):
    rows = daily_rows(report)
    joint = report['joint']
    curves = {key: setup_study.factors(joint, key) for key in joint['fixed']}
    baseline = curves.pop('morning')
    cash = [1.0] * len(baseline)
    stats = dict(paired=setup_study.paired_blocks(curves['breadth'], baseline),
                 cash=setup_study.paired_blocks(curves['breadth'], cash), random=random_check(joint, 'breadth'),
                 maximum_vs_morning=maximum_check(curves, baseline), maximum_vs_cash=maximum_check(curves, cash))
    return rows, stats


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--daily', type=Path, required=True)
    args = parser.parse_args()
    records, summary = audit(json.loads(args.report.read_bytes()))
    with args.daily.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['信号日', '结算日', '参照上涨数', '参照有效数', '早盘强势数', '14:50目标',
                         '14:50涨幅(%)', '竞价指示时间', '指示价(分)', '模拟申报时刻', '限价(分)',
                         '收盘撮合快照', '买入股数', '买入金额(分)', '次日最后卖出', '未卖股数', '状态',
                         '已清仓净损益(分)', '账户权益(分)'])
        writer.writerows(records)
    print(json.dumps(summary, allow_nan=False, indent=2))
