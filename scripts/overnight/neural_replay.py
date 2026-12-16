"""逐期重训、逐时点决策，复用同一收盘成交和次日卖出撮合。"""
import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

import numpy as np

from . import adaptive_model as timing
from . import adaptive_study as ledger
from . import neural_model as net
from .portfolio import clock


def decision(observations, valid, scores, *, weak=False, short=None, confirmation='guarded'):
    path = []
    for node, now in enumerate(timing.DECISIONS):
        if not valid[node]:
            path.append(dict(time=clock(now), edge=None, probability=None))
            continue
        edge, probability = map(float, scores[node])
        path.append(dict(time=clock(now), edge=edge, probability=probability))
        if short is not None:
            if not 0 < node < len(timing.DECISIONS) - 3 or abs(observations[node][net.BID]) >= 3:
                continue
            move, decline = map(float, short[node])
            path[-1].update(move=move, decline=decline)
            profitable = edge > 0 and probability > .5
            falling = move > 0 and decline > .5
            confirmed = {'price_volume': True, 'cash_only': profitable, 'bid_only': falling,
                         'guarded': profitable and falling}
            trigger = timing.weakening(observations[node]) and confirmed[confirmation]
        elif weak:
            trigger = node and timing.weakening(observations[node]) and edge > 0 and probability > .5
        elif not node:
            trigger = edge >= .006 and probability >= .65
        else:
            trigger = edge >= .003 and probability >= .60
        if trigger:
            return dict(node=node, reason='intraday' if node else 'auction', path=path)
    return dict(node=None, reason='deadline', path=path)


def first_weakness(row, forecasts, seen, reference):
    for i, features in enumerate(row['x'][1:], 1):
        if features is None or not timing.weakening(features):
            continue
        event = dict(node=i, seen=seen, difference=row['y'][i], reference=reference)
        for name in (*net.VIEWS, 'balanced'):
            edge, probability = forecasts[name][i]
            event[name] = dict(edge=float(edge), probability=float(probability))
        # The later bid is only a diagnostic. It never participates in a sell decision.
        later = row['x'][i + 3] if i + 3 < len(row['x']) else None
        event['recover'] = None
        event['decline'] = None
        event['short'] = None
        if i + 3 < len(row['x']) and abs(features[net.BID]) < 3:
            move, decline = forecasts['short'][i]
            event['short'] = dict(move=float(move), probability=float(decline))
        if later is not None and max(abs(later[net.BID]), abs(features[net.BID])) < 3:
            event['recover'] = later[net.BID] > features[net.BID]
            event['decline'] = later[net.BID] < features[net.BID]
        return event
    return None


def evaluate_trade(row, order, choices, old):
    if (order['buy'] != old['buy'] or order['code'] != old['code']
            or order['date'] != old['date'] or order['due'] != old['due']):
        raise ValueError('两轮买入日期、股票或数量不同')
    exits = {name: ledger.execute(row, order, 'full', {'full': choice}) for name, choice in choices.items()}
    primary = {'full': choices['sequence']}
    for rule in ('force', 'force_slip', 'slip', 'slow'):
        exits[rule] = ledger.execute(row, order, rule, primary)
    for rule in ('slip', 'slow'):
        exits[f'guard_{rule}'] = ledger.execute(row, order, rule, {'full': choices['guarded']})
    if exits['force'] != old['exits']['force']:
        raise ValueError('强制退出账本不符')
    exits['previous'] = ledger.execute(row, order, 'confirmed', old['decisions'])
    if exits['previous'] != old['exits']['confirmed']:
        raise ValueError('上轮盘中确认无法复现')
    return dict(date=order['date'], due=order['due'], code=order['code'], buy=order['buy'],
                decisions=choices, exits=exits)


def check_dates(days):
    if len(days) <= timing.WARMUP:
        raise ValueError('预热后没有可比较交易日')
    for i, day in enumerate(days):
        if not day['date'] < day['due'] or i and days[i - 1]['due'] != day['date']:
            raise ValueError('买入和卖出日不连续')


def simulate(panel, previous):
    days = panel['days']
    check_dates(days)
    features = [net.signals(day) for day in days]
    ledgers = panel['ledgers']
    targets = {}
    trades = {key: [] for key in ledgers}
    for key, buys in ledgers.items():
        if len({o['date'] for o in buys}) != len(buys):
            raise ValueError('同一账户每日只可持有一个新目标')
        for order, old in zip(buys, previous['trades'][key], strict=True):
            targets.setdefault((order['date'], order['code']), []).append((key, order, old))
    for day in days[:timing.WARMUP]:
        for row in day['rows']:
            targets.pop((day['date'], row['code']), None)
    periods, potentials = [], []
    for start in range(timing.WARMUP, len(days), net.BLOCK):
        stop = min(len(days), start + net.BLOCK)
        begin = max(0, start - timing.WINDOW)
        history = [(features[i], [r['y'] for r in days[i]['rows']]) for i in range(begin, start)]
        train = net.training(history, features[start].due)
        balanced = net.training(history, features[start].due, balance_days=True)
        brief = [(day, net.short_labels(day)) for day, _ in history]
        short = net.training(brief, features[start].due, balance_days=True)
        _, y, weights, seen = train
        reference = float(np.average(y > 0, weights=weights))
        periods.append(dict(train_first=days[begin]['due'], train_end=days[start - 1]['due'],
                            first=days[start]['due'], last=days[stop - 1]['due'], nodes=len(y),
                            unique_codes=len(seen), reference=reference, short_nodes=len(short[1]),
                            short_reference=float(np.average(short[1] > 0, weights=short[2]))))
        # One fixed set of parameters per block. The forward pass is row-wise.
        inputs = np.concatenate([d.inputs for d in features[start:stop]], axis=0)
        predictions = {name: net.forecast(train, inputs.reshape(-1, net.INPUTS), name)
                       for name in net.VIEWS}
        predictions['balanced'] = net.forecast(balanced, inputs.reshape(-1, net.INPUTS), 'sequence')
        predictions['short'] = net.forecast(short, inputs.reshape(-1, net.INPUTS), 'sequence')
        cursor = 0
        for i in range(start, stop):
            day = days[i]
            for j, row in enumerate(day['rows']):
                code = row['code']
                block = slice(cursor, cursor + len(timing.DECISIONS))
                scores = {name: values[:, block].mean(axis=0) for name, values in predictions.items()}
                for seed, values in zip(net.SEEDS, predictions['sequence'], strict=True):
                    scores[f'seed{seed}'] = values[block]
                cursor = block.stop
                valid = features[i].valid[j]
                choices = {k: decision(row['x'], valid, v) for k, v in scores.items() if k != 'short'}
                choices['weak'] = decision(row['x'], valid, scores['sequence'], weak=True)
                choices['balanced_weak'] = decision(row['x'], valid, scores['balanced'], weak=True)
                for rule in ('guarded', 'price_volume', 'cash_only', 'bid_only'):
                    choices[rule] = decision(row['x'], valid, scores['balanced'], short=scores['short'],
                                             confirmation=rule)
                for k, seed in enumerate(net.SEEDS):
                    choices[f'guard{seed}'] = decision(row['x'], valid, predictions['balanced'][k, block],
                                                       short=predictions['short'][k, block])
                for key, order, old in targets.pop((day['date'], code), []):
                    trades[key].append(evaluate_trade(row, order, choices, old))
                potential = dict(date=day['date'], due=day['due'], code=code,
                                 weakness=first_weakness(row, scores, code in seen, reference))
                for key, choice in choices.items():
                    node = choice['node']
                    diff = None if row['forced_remaining'] else 0
                    if node is not None:
                        diff = row['y'][node]
                    potential[key] = dict(node=node, difference=diff)
                potentials.append(potential)
        if cursor != len(inputs) * len(timing.DECISIONS):
            raise ValueError('预测数量与当期股票日不符')
        print(f"{days[stop - 1]['due']} 已完成 {stop - timing.WARMUP} 个评估日", file=sys.stderr, flush=True)
    if targets:
        raise ValueError('原始持仓未完整匹配')
    return dict(periods=periods, trades=trades, potential=potentials)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('--previous', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('请指定新的回放输出文件')
    data = args.panel.read_bytes()
    panel = json.loads(data)
    prior = args.previous.read_bytes()
    previous = json.loads(prior)
    digest = sha256(data).hexdigest()
    if previous['panel_sha256'] != digest:
        parser.error('上轮结果与本次样本摘要不匹配')
    result = simulate(panel, previous)
    result.update(panel_sha256=digest, previous_sha256=sha256(prior).hexdigest(),
                  days=[dict(date=d['date'], due=d['due']) for d in panel['days'][timing.WARMUP:]],
                  split=panel['split'], capital_fen=panel['settings']['capital'] * 100,
                  seeds=net.SEEDS, numpy_version=np.__version__)
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(f"完成 {len(result['periods'])} 个训练窗口，{len(result['potential'])} 个股票日")


if __name__ == '__main__':
    main()
