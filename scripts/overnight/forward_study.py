"""复核已结算的滚动预测、日 K 和量价条件，导出每日模拟结果。"""
import argparse
import csv
import json
from fractions import Fraction
from hashlib import sha256
from math import prod
from pathlib import Path
from random import Random
from statistics import fmean

from . import climate_study, cohorts, forward_signals, path_outcomes, setup_study, validation
from .replay import board


def segment(report, key, start, stop):
    account = report['accounts'][key]
    capital = report['settings']['capital'] * 100
    result = validation.segment(account, capital, start, stop)
    nav = result['initial_fen']
    factors = []
    for point in account['equity'][start:stop]:
        factors.append(point['equity_fen'] / nav)
        nav = point['equity_fen']
    result['without_three'] = prod(sorted(factors)[:-3]) - 1 if len(factors) > 3 else None
    return result


def describe(rows, budget):
    summary = path_outcomes.describe(rows)
    profits = [forward_signals.fixed_return(r, budget) for r in rows]
    summary['after_check'] = path_outcomes.mean_known(profits)
    return summary


def observations(samples, budget):
    rows = [r for s in samples if s['market']['active'] for r in s['records'] if 'factors' in r]
    groups = {key: [r for r in rows if r['factors'][key]] for key in forward_signals.FILTERS}
    groups['all'] = rows
    groups['trend_unknown'] = [r for r in rows if r['factors']['trend'] is None]
    for key in ('net', 'hit'):
        available = [r for r in rows if r['prediction'] and r['prediction'][key] is not None]
        cutoff = 0 if key == 'net' else .25
        groups[key + '_high'] = [r for r in available if r['prediction'][key] > cutoff]
        groups[key + '_low'] = [r for r in available if r['prediction'][key] <= cutoff]
    return {key: describe(values, budget) for key, values in groups.items()}


def high_pairs(rows):
    """One-to-one, within a day. Never use the next morning or auction to match."""
    below = [r for r in rows if r['factors']['below']]
    above = [r for r in rows if not r['factors']['below']]
    for a, b, gap in matched_pairs(below, above):
        yield dict(below=a, above=b, gap=gap)


def comparable_gap(left, right):
    a, b = left['code'], right['code']
    if a[-2:] != b[-2:] or board(a) != board(b):
        return None
    gap = abs(Fraction(left['price_fen'], left['reference_fen'])
              - Fraction(right['price_fen'], right['reference_fen']))
    return gap if gap * 100 <= 1 else None


def matched_pairs(first, second):
    """Greedily match two disjoint groups from one session, closest return first."""
    edges = []
    for left in first:
        for right in second:
            gap = comparable_gap(left, right)
            if gap is not None:
                edges.append((gap, left['code'], right['code']))
    used = set()
    for gap, a, b in sorted(edges):
        if a not in used and b not in used:
            used.update((a, b))
            yield a, b, float(gap)


def high_outcomes(row, budget):
    net = forward_signals.fixed_return(row, budget)
    values = dict(hit=row['hit'], net=net, loss=min(0, net) if net is not None else None)
    ref = row['next_reference_fen']
    for i, (price, shares) in enumerate(zip(row['morning_fen'], row['morning_shares'], strict=True)):
        values[f'change{i}'] = price / ref - 1 if price and ref else None
        values[f'volume{i}'] = shares / row['typical_shares'] if shares is not None else None
    return values


def matched_highs(samples, budget):
    daily = []
    for sample in samples:
        if not sample['market']['active']:
            continue
        rows = {r['code']: r for r in sample['records'] if 'factors' in r}
        pairs = list(high_pairs(rows.values()))
        if not pairs:
            continue
        for pair in pairs:
            for side in ('below', 'above'):
                pair[side + '_outcome'] = high_outcomes(rows[pair[side]], budget)
        deltas = {}
        for key in pairs[0]['below_outcome']:
            differences = []
            for pair in pairs:
                left, right = pair['below_outcome'][key], pair['above_outcome'][key]
                if left is not None and right is not None:
                    differences.append(left - right)
            deltas[key] = fmean(differences) if len(differences) == len(pairs) else None
        daily.append(dict(date=sample['date'], pairs=pairs, deltas=deltas))
    summary = {k: path_outcomes.mean_known(d['deltas'][k] for d in daily)
               for k in daily[0]['deltas']} if daily else {}
    return dict(daily=daily, summary=summary)


def fixed_drawdown(profits, capital):
    equity = peak = capital
    drawdown = 0
    for profit in profits:
        equity += profit
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    return drawdown


def exposure_check(report, draws=climate_study.DRAWS):
    profits, kept = [], []
    for sample, signal in zip(report['samples'], report['signals'], strict=True):
        target = signal['picks']['breadth']
        if not target:
            continue
        row = next(r for r in sample['records'] if r['code'] == target[0]['code'])
        if row['value_fen'] is not None:
            profits.append(row['net_fen'])
            if signal['picks']['below']:
                kept.append(row['net_fen'])
    counts = dict(total=len(profits), kept=len(kept), unresolved=profits.count(None))
    if None in profits or not kept:
        return dict(counts, draws=0)
    capital = report['settings']['capital'] * 100
    observed = fixed_drawdown(kept, capital)
    rng = Random(climate_study.SEED)
    lower = both = 0
    for _ in range(draws):
        random_slots = [profits[i] for i in sorted(rng.sample(range(len(profits)), len(kept)))]
        if fixed_drawdown(random_slots, capital) <= observed:
            lower += 1
            both += sum(random_slots) >= sum(kept)
    return dict(counts, baseline=fixed_drawdown(profits, capital), observed=observed, draws=draws,
                lower_or_equal=lower, lower_with_at_least_same_profit=both)


def verify_signals(report):
    """Recompute predictions from the exported frames. Never reveal the current label before ranking."""
    settings = report['settings']
    budget = settings['capital'] * 100 // settings['count']
    library = forward_signals.Library(budget)
    previous = None
    predictions = 0
    for sample, signal in zip(report['samples'], report['signals'], strict=True):
        day, due = sample['date'], sample['due']
        if not sample['history_end'] < day < due or signal['date'] != day:
            raise ValueError('分时、日 K 或下一交易日错位')
        if previous:
            library.reveal(previous, day)
        state = sample['market']
        strong = []
        for r in sample['records']:
            if r['price_fen'] >= r['upper_fen'] or r['price_fen'] * 100 < 107 * r['reference_fen']:
                raise ValueError('候选涨幅不合格或已涨停')
            if not r['daily'] or r['prices'][0] * 100 < 103 * r['reference_fen']:
                continue
            strong.append(r)
            prediction = library.predict(day, r, state['breadth']) if state['known'] else None
            if r['prediction'] != prediction or r['accepted'] != signal['checks'][r['code']]['accepted']:
                raise ValueError('历史近邻或竞价复核变化')
            predictions += int(prediction is not None)
        ranked = sorted(strong, key=lambda r: (-r['gain'], r['code'])) if state['active'] else []
        net = forward_signals.pick(ranked, 'net')
        hit = forward_signals.pick(ranked, 'hit')
        targets = dict(breadth=ranked[:1], timed=ranked[:1] if net else [], net=net, hit=hit)
        for key, expected in targets.items():
            if [r['code'] for r in signal['frozen'][key]] != [r['code'] for r in expected]:
                raise ValueError(f'{day} {key} 与重算目标不同')
        previous = sample
    if previous['due'] != report['pending']['sample']['date']:
        raise ValueError('待结算日与最后一个结算日不一致')
    return predictions


def analyze(report):
    predictions = verify_signals(report)
    samples, signals = report['samples'], report['signals']
    old, n = report['summary']['old'], len(signals)
    warm = forward_signals.WARMUP
    split = sum(s['date'] < report['split'] for s in signals)
    if not warm < split < old <= n:
        raise ValueError('预热、前后段或新增日期不符')
    periods = dict(original=(0, old), full=(0, n), common=(warm, n), early=(warm, split), later=(split, n))
    if old < n:
        periods['added'] = (old, n)
    stats = {name: {period: segment(report, name, a, b) for period, (a, b) in periods.items()}
             for name in report['accounts']}
    curves = {key: setup_study.factors(report, key)[warm:] for key in forward_signals.MODELS}
    paired = {}
    for left, right in (('net', 'timed'), ('net', 'breadth'), ('hit', 'breadth'), ('net', 'hit')):
        paired[left + '_minus_' + right] = setup_study.paired_blocks(curves[left], curves[right])
    changes = {k: v for k, v in curves.items() if k not in ('breadth', 'timed')}
    maximum = climate_study.maximum_check(changes, curves['breadth'])
    common = dict(samples=samples[warm:], signals=signals[warm:])
    fixed = {name: cohorts.fixed_slots(common, 1, model=name) for name in forward_signals.MODELS}
    budget = report['settings']['capital'] * 100 // report['settings']['count']
    observations_by_group = observations(samples[warm:], budget)
    return dict(stats=stats, paired=paired, maximum=maximum, fixed=fixed, groups=observations_by_group,
                predictions=predictions, periods=periods, matched_highs=matched_highs(samples, budget),
                exposure=exposure_check(report))


def daily(report):
    accounts = report['accounts']
    names = ('breadth', 'timed', 'net', 'hit')
    trades = {name: {t['date']: t for t in accounts[name + '_0955_base']['trades']} for name in names}
    lines = []
    for i, (sample, signal) in enumerate(zip(report['samples'], report['signals'], strict=True)):
        state = sample['market']
        rows = {r['code']: r for r in sample['records'] if 'factors' in r}
        for model in names:
            account = accounts[model + '_0955_base']
            point = account['equity'][i]
            target = signal['frozen'][model]
            code = target[0]['code'] if target else ''
            record = rows.get(code, {})
            prediction = record.get('prediction') or {}
            check = signal['checks'].get(code, {})
            trade = trades[model].get(sample['date'], {})
            if (point['date'] != sample['due'] or bool(trade) != bool(signal['picks'][model])
                    or trade and (trade['code'] != code or trade['due'] != sample['due'])):
                raise ValueError('日期或订单与选股不符')
            auction = trade.get('auction', {})
            buy, sales = trade.get('buy') or {}, trade.get('sales', [])
            if any(s['time'] >= '10:00:00' for s in sales):
                raise ValueError('出现超时成交')
            lines.append([sample['date'], sample['due'], model, state['rising'], state['known'], len(rows),
                          code, record.get('price_fen'), prediction.get('net'), prediction.get('hit'),
                          check.get('time'), auction.get('submit'), auction.get('limit_fen'),
                          buy.get('time'), buy.get('shares'), sales[-1]['time'] if sales else None,
                          trade.get('remaining'), trade.get('status') or check.get('reason') or '空仓',
                          record.get('hit'), trade.get('net_fen'), point['equity_fen']])
    return lines


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--daily', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.daily.exists() or args.output.resolve() == args.daily.resolve():
        parser.error('请分别指定新的报告和明细文件')
    body = args.report.read_bytes()
    source = json.loads(body)
    result = analyze(source)
    result['report_sha256'] = sha256(body).hexdigest()
    records = daily(source)
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.daily.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['信号日', '结算日', '规则', '上涨数', '参照数', '强势数', '目标', '14:50价(分)',
                         '近邻净收益均值', '近邻触及比例', '指示时刻', '模拟申报', '限价(分)', '收盘撮合',
                         '买入股数', '最后卖出', '未清股数', '状态', '次日触及3%', '已清净损益(分)', '权益(分)'])
        writer.writerows(records)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(f"已核对 {result['predictions']} 组近邻，导出 {len(records)} 行")
