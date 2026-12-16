"""Pair each frozen signal with its next morning, including unfilled orders."""
from bisect import bisect_left
from operator import attrgetter
from statistics import fmean, median

from .auction import AuctionAccount
from .paths import BANDS, band
from .patterns import outcome
from .replay import DEADLINE, OPEN


def orders(market, items, settings, following):
    result = {}
    for row in items:
        code = row['code']
        account = AuctionAccount(settings, '0955')
        account.enter(market, [row], following)
        result[code] = account
        close = market.tapes[code].close
        if close and close.price > 0:
            row.update(close_fen=close.price, close_band=band(close.price, row['reference_fen']))
    return result


def morning(tape, freshness):
    """Last trade snapshot strictly before each five-minute boundary."""
    quotes = tape.exits if tape else []
    first = next((q for q in quotes if OPEN <= q.second <= OPEN + freshness and q.price > 0), None)
    prices, increments = [], []
    previous = 0
    for end in range(OPEN + 300, DEADLINE + 1, 300):
        index = bisect_left(quotes, end, key=attrgetter('second')) - 1
        q = quotes[index] if index >= 0 else None
        valid = q and OPEN <= q.second and end - 1 - q.second <= freshness
        prices.append(q.price if valid and q.price > 0 else None)
        total = q.volume if valid and q.volume >= 0 else None
        increments.append(total - previous if previous is not None and total is not None and total >= previous else None)
        previous = total
    return dict(first_fen=first.price if first else None, morning_fen=prices, morning_shares=increments)


def resolve(market, items, probes):
    for row in items:
        code = row['code']
        trade = probes[code].orders[0]
        if trade['due'] != market.day:
            raise ValueError('分时配对须为下一交易日')
        tape = market.tapes.get(code)
        label = outcome(market, code, 'reference')
        row.update(**morning(tape, probes[code].settings.freshness),
                   next_reference_fen=label['base_fen'], hit=label['hit'], peak=label['peak_return'],
                   low_open=trade.get('diagnostics', {}).get('low_open'), status=trade['status'],
                   remaining=trade['remaining'], net_fen=trade.get('net_fen'),
                   value_fen=trade['buy']['value_fen'] if trade['buy'] else None)


def later(market, items):
    """For plots only. The last checkpoint is after the afternoon selection."""
    for row in items:
        tape = market.tapes.get(row['code'])
        if tape and tape.path:
            row['later_fen'] = [tape.path[i] for i in (23, 35, 45)]
            row['later_shares'] = [tape.path_volume[i] for i in (23, 35, 45)]
            if tape.close and tape.close.price > 0 and tape.close.volume > 0:
                row['later_fen'].append(tape.close.price)
                row['later_shares'].append(tape.close.volume)


def mean_known(values):
    known = [v for v in values if v is not None]
    return dict(known=len(known), mean=fmean(known) if known else None)


def describe(rows):
    closed = [r for r in rows if r['net_fen'] is not None]
    returns = [r['net_fen'] / r['value_fen'] for r in closed]
    points = []
    for i in range(6):
        changes = [r['morning_fen'][i] / r['next_reference_fen'] - 1 for r in rows
                   if r['next_reference_fen'] and r['morning_fen'][i]]
        volumes = [r['morning_shares'][i] / r['typical_shares'] for r in rows
                   if r['morning_shares'][i] is not None]
        points.append(dict(change=mean_known(changes), relative_shares=mean_known(volumes)))
    return dict(n=len(rows), hit=mean_known(r['hit'] for r in rows),
                low_open=mean_known(r['low_open'] for r in rows), morning=points,
                bought=sum(r['value_fen'] is not None for r in rows), sold=len(closed),
                wins=sum(v > 0 for v in returns), net=mean_known(returns),
                median_net=median(returns) if returns else None)


def groups(samples):
    rows = [row for sample in samples for row in sample['records']]
    return {key: {name: describe([r for r in rows if r.get(key) == name]) for name in BANDS}
            for key in ('band', 'close_band')}
