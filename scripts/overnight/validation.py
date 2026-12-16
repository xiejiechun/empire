"""Predefined time split, metrics on contiguous equity and adverse scenarios."""
from collections import Counter
from math import prod


def segment(account, initial, begin, end):
    curve = account['equity']
    opening = initial if begin == 0 else curve[begin - 1]['equity_fen']
    period = curve[begin:end]
    orders = [t for t in account['trades'] if period[0]['date'] <= t['due'] <= period[-1]['date']]
    bought = [t for t in orders if t['buy']]
    sold = [t for t in bought if not t['remaining']]
    changes = []
    peak = previous = opening
    drawdown = 0
    for item in period:
        value = item['equity_fen']
        changes.append(value / previous - 1)
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
        previous = value
    return dict(start=period[0]['date'], end=period[-1]['date'], days=len(period), initial_fen=opening,
                profit_fen=previous - opening, net=previous / opening - 1, drawdown=drawdown,
                worst=min(changes), best=max(changes), positive=sum(v > 0 for v in changes),
                without_best=prod(1 + v for v in changes) / (1 + max(changes)) - 1,
                orders=len(orders), bought=len(bought), sold=len(sold),
                trade_days=len({t['date'] for t in bought}), wins=sum(t['net_fen'] > 0 for t in sold),
                partial=sum(t['auction']['partial'] for t in bought),
                exits=dict(Counter(t.get('exit_reason', 'missing') for t in bought)))


def compare(accounts, signals, split, capital):
    initial = capital * 100
    n = len(signals)
    all_days = {k: segment(a, initial, 0, n) for k, a in accounts.items() if k.endswith('_base')}
    result = dict(full=all_days, split=split, chosen=None)
    if not split:
        return result
    boundary = sum(s['date'] < split for s in signals)
    if not 0 < boundary < n:
        raise ValueError('留出日期须把信号日分成两个非空区间')
    train = {k: segment(accounts[k], initial, 0, boundary) for k in all_days}
    qualified = [k for k, v in train.items() if v['trade_days'] * 2 >= boundary and v['bought'] == v['sold']]
    chosen = min(qualified, key=lambda k: (train[k]['drawdown'] - train[k]['net'], k), default=None)
    test = {k: segment(a, initial, boundary, n) for k, a in accounts.items()}
    result.update(chosen=chosen, train=train, test=test)
    if chosen:
        _, policy, _ = chosen.rsplit('_', 2)
        base = test[chosen]
        reference = 'liquidity_' + policy + '_base'
        result.update(benchmark=reference, checks=dict(
            positive=base['net'] > 0, beats_liquidity=base['net'] > test[reference]['net'],
            without_best=base['without_best'] > 0, stressed=test[chosen[:-4] + 'slip']['net'] > 0,
            all_sold=base['bought'] > 0 and base['bought'] == base['sold']))
    return result
