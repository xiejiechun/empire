"""Matched 09:45 signals on the exact shares of the price/volume strategy."""
from collections import Counter, defaultdict
from datetime import date

from .auction import attempts
from .gaps import daily_bars
from .path_outcomes import morning
from .portfolio import clock, sell_quotes
from .replay import OPEN, calendar, load_market
from .risk import fixed_exit


def condition(curve):
    prices, shares = curve['morning_fen'], curve['morning_shares']
    if None in (prices[1], prices[2], shares[1], shares[2]):
        return 'unknown'
    if prices[2] >= prices[1]:
        return 'no_drop'
    return 'fading' if shares[2] < shares[1] else 'steady_or_rising'


def compare(market, trade, row, settings):
    code = trade['code']
    tape = market.tapes.get(code)
    curve = morning(tape, settings.freshness)
    held = dict(code=code, due=market.day, buy=trade['buy'], remaining=trade['buy']['shares'],
                mark_fen=trade['buy']['levels_fen'][0][0], dividend_fen=0, sales=[])
    matched = fixed_exit(market, held, settings)
    if (any(row[k] != v for k, v in curve.items()) or matched.get('net_fen') != trade.get('net_fen')
            or matched['remaining'] != trade['remaining'] or matched['status'] != trade['status']):
        raise ValueError(f'{market.day} {code} 量价或 09:55 成交与原结果不一致')
    signal = condition(curve)
    result = dict(code=code, date=trade['date'], due=trade['due'], signal=signal, shares=held['remaining'],
                  previous_volume=curve['morning_shares'][1], recent_volume=curve['morning_shares'][2],
                  previous_price=curve['morning_fen'][1], recent_price=curve['morning_fen'][2],
                  fixed_net_fen=matched.get('net_fen'), fixed_remaining=matched['remaining'])
    if signal in ('fading', 'steady_or_rising'):
        start = OPEN + 900 + settings.reaction
        quotes = attempts(tape.exits, start, settings.freshness)
        status = sell_quotes(market, held, settings, tape, start, quotes)
        result.update(status=status, ready=clock(start), sales=held['sales'], remaining=held['remaining'])
        if not held['remaining']:
            proceeds = sum(o['cash_delta_fen'] for o in held['sales'])
            result['net_fen'] = proceeds + trade['buy']['cash_delta_fen'] + trade['dividend_fen']
            if result['fixed_net_fen'] is not None:
                result['difference_fen'] = result['net_fen'] - result['fixed_net_fen']
    return result


def replay(engine, pool, report, settings):
    if report['select_only']:
        raise ValueError('卖点比较需要完整回测')
    signals = [date.fromisoformat(s['date']) for s in report['signals']]
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, signals[0], signals[-1], False)
    if days[:-1] != signals or str(days[-1]) != report['pending']['date']:
        raise ValueError('路径研究日期与交易日历不一致')
    samples = {s['date']: {r['code']: r for r in s['records']} for s in report['samples']}
    grouped = defaultdict(list)
    for trade in report['accounts'][report['primary']]['trades']:
        if trade['buy']:
            grouped[trade['date']].append(trade)
    rows = []
    for day, due in zip(signals, days[1:], strict=True):
        trades = grouped[str(day)]
        if not trades:
            continue
        codes = {t['code'] for t in trades}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            previous = {k: v[1] for k, v in daily_bars(conn, day).items()}
            market = load_market(conn, pool, due, codes, settings, subset=codes, previous=previous)
        for trade in trades:
            if trade['due'] != str(due):
                raise ValueError('卖出日期不是下一交易日')
            row = samples[str(day)][trade['code']]
            rows.append(compare(market, trade, row, settings))
    summary = dict(bought=len(rows), signals=dict(Counter(r['signal'] for r in rows)))
    for key in ('fading', 'steady_or_rising'):
        values = [r['difference_fen'] for r in rows if r['signal'] == key and 'difference_fen' in r]
        summary[key] = dict(paired=len(values), improved=sum(v > 0 for v in values),
                            worse=sum(v < 0 for v in values), difference_fen=sum(values))
    return dict(summary=summary, trades=rows)
