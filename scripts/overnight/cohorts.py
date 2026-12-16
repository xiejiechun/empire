"""核对两个交易池的同日同板块差异、人工申报名额和提前卖出效果。"""
import argparse
import json
from collections import defaultdict
from hashlib import sha256
from math import prod
from pathlib import Path
from statistics import fmean, median

from . import paths, strength, transfer
from .gaps import POOL_SIZE
from .replay import board

EXCLUDED_DAYS = ('2026-08-04', '2026-08-05', '2026-11-23')


def check_inputs(reference, validation):
    key = transfer.ISOLATED
    if (reference['primary'] != transfer.PRIMARY or validation['primary'] != key
            or reference.get('group', 2) != 2 or validation['group'] != 3
            or reference['report_sha256'] != validation['report_sha256']
            or reference['split'] != validation['split']
            or reference['settings'][key] != validation['settings'][key]):
        raise ValueError('需要同源、同设置的第二组和第三组回放')
    if not reference['signals']:
        raise ValueError('缺少交易日')
    previous = None
    for left, right, old, new in zip(reference['signals'], validation['signals'],
                                     reference['samples'], validation['samples'], strict=True):
        day = left['date']
        if (not day == right['date'] == old['date'] == new['date'] < old['due']
                or old['due'] != new['due'] or (previous and previous != day)
                or not left['history_end'] == right['history_end'] < day):
            raise ValueError(f'{day} 日期或日线截止日不符')
        previous = old['due']
        leaders, second, third = map(set, (left['primary_pool'], left['pool'], right['pool']))
        if (leaders != set(right['primary_pool']) or left['primary_locked'] != right['primary_locked']
                or any(len(group) != POOL_SIZE for group in (leaders, second, third))
                or len(leaders | second | third) != POOL_SIZE * 3):
            raise ValueError(f'{day} 预选池重叠或参照组不一致')
        for sample, pool in ((old, second), (new, third)):
            codes = {r['code'] for r in sample['records']}
            if len(codes) != len(sample['records']) or not codes <= pool:
                raise ValueError(f'{day} 样本重复或不在预选池中')


def by_board(records, budget):
    """Match before the top-five cap. A missed order leaves its entire slot in cash."""
    selected = strength.select(records, len(records))['below']
    rows = {r['code']: r for r in records}
    groups = defaultdict(lambda: {False: [], True: []})
    for item in selected:
        code = item['code']
        row = rows[code]
        if row['linked'] is not None:
            key = code[-2:] + '_' + board(code)
            groups[key][row['linked']].append(paths.slot_return(row, budget))
    matches = []
    for key, sides in sorted(groups.items()):
        isolated, linked = sides[False], sides[True]
        if not isolated or not linked:
            continue
        diff = None
        if None not in isolated and None not in linked:
            diff = fmean(isolated) - fmean(linked)
        matches.append(dict(board=key, isolated=len(isolated), linked=len(linked), difference=diff))
    return matches


def matched_days(samples, budget):
    details = {}
    for sample in samples:
        pairs = by_board(sample['records'], budget)
        if pairs:
            values = [p['difference'] for p in pairs]
            details[sample['date']] = dict(pairs=pairs, mean=None if None in values else fmean(values))
    valid = {d: v['mean'] for d, v in details.items() if v['mean'] is not None}
    rest = [v for d, v in valid.items() if d not in EXCLUDED_DAYS]
    return dict(days=details, known=len(valid), unresolved=len(details) - len(valid),
                wins=sum(v > 0 for v in valid.values()), mean=fmean(valid.values()) if valid else None,
                median=median(valid.values()) if valid else None, rest_days=len(rest),
                rest_mean=fmean(rest) if rest else None)


def fixed_slots(report, limit, *, allowed=None, model='isolated'):
    orders = []
    frozen = 0
    for signal, sample in zip(report['signals'], report['samples'], strict=True):
        rows = {r['code']: r for r in sample['records']}
        shortlist = signal['frozen'][model]
        accepted = [p for p in shortlist if signal['checks'][p['code']]['accepted']]
        if accepted != signal['picks'][model]:
            raise ValueError('复核后的名单与委托不一致')
        for item in shortlist[:limit]:
            code = item['code']
            if allowed is not None and (signal['date'], code) not in allowed:
                continue
            frozen += 1
            if signal['checks'][code]['accepted']:
                orders.append((signal['date'], rows[code]))
    bought = [(d, row['net_fen']) for d, row in orders if row['value_fen'] is not None]
    closed = [(d, v) for d, v in bought if v is not None]
    remaining = [v for d, v in bought if d not in EXCLUDED_DAYS]
    return dict(frozen=frozen, orders=len(orders), bought=len(bought), sold=len(closed),
                days=len({d for d, _ in bought}), wins=sum(v > 0 for _, v in closed),
                net_fen=sum(v for _, v in closed) if len(closed) == len(bought) else None,
                rest_fen=sum(remaining) if None not in remaining else None)


def hit_vote(row, history, labels, mode, *, vector=None):
    nearest = paths.nearest_examples(row, history, mode, vector=vector)
    keys = [(past.date, past.code) for _, past in nearest]
    outcomes = [labels[k] for k in keys]
    if len(keys) != paths.NEIGHBORS or None in outcomes:
        return None
    return dict(rate=fmean(outcomes), matches=keys)


def morning_predictions(report, budget):
    samples = report['samples']
    history = []
    labels = {}
    forecasts = []
    total = 0
    for i, sample in enumerate(samples):
        day = sample['date']
        if i >= paths.WINDOW:
            window = samples[i - paths.WINDOW:i]
            if window[-1]['due'] != day:
                raise ValueError(f'{day} 历史窗口的次日标签尚未对齐')
            observed = [r['hit'] for past in window for r in past['records'] if r['hit'] is not None]
            total += len(sample['records'])
            for row in sample['records']:
                price = hit_vote(row, history, labels, 0)
                joint = hit_vote(row, history, labels, 1)
                if price and joint:
                    forecasts.append(dict(date=day, code=row['code'], base=fmean(observed),
                                          price=price, joint=joint, hit=row['hit']))
        history.append(paths.examples(day, sample['records'], budget))
        history = history[-paths.WINDOW:]
        labels.update({(day, row['code']): row['hit'] for row in sample['records']})

    known = [f for f in forecasts if f['hit'] is not None]
    scores = {}
    manual = {}
    for key in ('base', 'price', 'joint'):
        errors = []
        allowed = set()
        for f in forecasts:
            rate = f['base'] if key == 'base' else f[key]['rate']
            if key == 'base' or rate >= 0.5:
                allowed.add((f['date'], f['code']))
            if f['hit'] is not None:
                errors.append((rate - f['hit']) ** 2)
        scores[key] = fmean(errors) if errors else None
        manual[key] = fixed_slots(report, 1, allowed=allowed)
    return dict(total=total, known=len(known), hits=sum(f['hit'] for f in known),
                brier=scores, manual=manual, forecasts=forecasts)


def concentration(account, signals, capital):
    previous = capital * 100
    returns = {}
    for signal, point in zip(signals, account['equity'], strict=True):
        current = point['equity_fen']
        returns[str(signal['date'])] = current / previous - 1
        previous = current
    top = sorted(returns, key=returns.get, reverse=True)[:3]
    kept = [v for day, v in returns.items() if day not in EXCLUDED_DAYS]
    return dict(best_days=top, without_three=prod(1 + v for d, v in returns.items() if d not in top) - 1,
                without_fixed=prod(1 + v for v in kept) - 1)


def paired_exits(account):
    active = [t for t in account['trades'] if t['buy'] and t.get('exit_reason') != 'timeout']
    deltas = [t['net_fen'] - t['fixed_0955']['net_fen'] for t in active
              if t.get('net_fen') is not None and t['fixed_0955'].get('net_fen') is not None]
    return dict(triggered=len(active), known=len(deltas), improved=sum(v > 0 for v in deltas),
                worse=sum(v < 0 for v in deltas), difference_fen=sum(deltas) if len(active) == len(deltas) else None)


def exit_study(accounts, samples):
    result = {p: paired_exits(accounts[f'isolated_{p}_base']) for p in ('0935', '0945', 'confirmed')}
    paths_by_code = {(s['date'], row['code']): row for s in samples for row in s['records']}
    turning = []
    missing = 0
    for trade in accounts['isolated_0945_base']['trades']:
        if not trade['buy']:
            continue
        row = paths_by_code[trade['date'], trade['code']]
        first, second = row['morning_fen'][:2]
        if first is None or second is None:
            missing += 1
        elif first > trade['auction']['cross_fen'] and second < first:
            turning.append(trade)
    result['turning'] = dict(**paired_exits(dict(trades=turning)), missing=missing)
    return result


def analyze(report):
    settings = report['settings'][transfer.ISOLATED]
    budget = settings['capital'] * 100 // settings['count']
    comparison = {k: concentration(a, report['signals'], settings['capital'])
                  for k, a in report['accounts'].items()}
    limits = sorted({1, min(2, settings['count']), settings['count']})
    result = dict(boards=matched_days(report['samples'], budget), budget_fen=budget,
                  morning=morning_predictions(report, budget),
                  manual={n: fixed_slots(report, n) for n in limits}, concentration=comparison)
    if 'isolated_0945_base' in report['accounts']:
        result['exits'] = exit_study(report['accounts'], report['samples'])
    return result


def compare(reference, validation):
    check_inputs(reference, validation)
    return dict(excluded=EXCLUDED_DAYS, second=analyze(reference), third=analyze(validation))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path, help='第 121 至 240 名回放')
    parser.add_argument('validation', type=Path, help='第 241 至 360 名回放')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    bodies = [path.read_bytes() for path in (args.reference, args.validation)]
    result = compare(*(json.loads(body) for body in bodies))
    result['inputs_sha256'] = [sha256(body).hexdigest() for body in bodies]
    content = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(args.output)


if __name__ == '__main__':
    main()
