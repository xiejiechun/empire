"""冻结隔夜买入，按时间切出开盘竞价、盘中量价与严格 09:55 截止的可卖结果。"""
import sys
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date
from math import log2
from operator import attrgetter

from sqlalchemy import bindparam, text

from . import adaptive_model as model
from . import forward, forward_exits, paired
from .auction import attempts
from .portfolio import clock, executable, sell_quotes
from .replay import OPEN, calendar, cents, load_market
from .signals import side_levels

SECOND = attrgetter('second')
QUERY = text('SELECT unified_code,open,high,low,close,volume_shares FROM yuanhang_daily_price '
             'WHERE trade_date=:day AND unified_code IN :codes AND volume_shares>0'
             ).bindparams(bindparam('codes', expanding=True))


def daily(row, bar):
    opening, high, low, close, shares = bar
    if cents(close) != row['close_fen'] or not low <= min(opening, close) <= max(opening, close) <= high:
        raise ValueError('买入日日线不符')
    position = 2 * float((close - low) / (high - low)) - 1 if high > low else 0
    total = int(shares)
    late = row['volumes'][-1] - row['volumes'][-5]
    return [(cents(close) / row['reference_fen'] - 1) / .1, position,
            log2(total / row['typical_shares']), (cents(close) / row['daily']['high20'] - 1) / .1,
            row['daily']['gain5'] / .1, (cents(close) / row['prices'][-5] - 1) / .02, late / total / .1]


def as_of(quotes, cutoff, age):
    i = bisect_right(quotes, cutoff, key=SECOND) - 1
    if i >= 0 and cutoff - quotes[i].second <= age:
        return quotes[i]


def auction(tape, reference, typical):
    quotes = tape.opening if tape and not tape.missing_auction else ()
    cross = next((q for q in quotes if OPEN - 300 <= q.second < OPEN - 240
                  and q.price > 0 and q.volume > 0), None)
    prices = []
    for t in (OPEN - 600, OPEN - 360):
        q = as_of(quotes, t, 60)
        valid = q and q.bids and q.asks and q.bids[0] == q.asks[0] and min(q.bids[0]) > 0
        prices.append(q.bids[0][0] if valid else None)
    early, late = prices
    info = dict(early=early, late=late, price=cross.price if cross else None,
                shares=cross.volume if cross else None, time=clock(cross.second) if cross else None)
    x = [(cross.price / reference - 1) / .03 if cross and reference else 0,
         log2(1 + cross.volume / typical * 100) if cross else 0,
         (late / early - 1) / .02 if late and early else 0,
         (cross.price / late - 1) / .02 if cross and late else 0,
         int(not cross), int(not early or not late)]
    return info, x


def features(market, row, bar):
    code = row['code']
    tape = market.tapes.get(code)
    ref = market.reference(code)
    info, call = auction(tape, ref, row['typical_shares'])
    fixed = daily(row, bar) + call
    quotes = tape.exits if tape else []
    observations = []
    peak = cursor = 0
    for node, now in enumerate(model.DECISIONS):
        live = []
        if node:
            while cursor < len(quotes) and quotes[cursor].second <= now:
                levels, _ = executable(market, code, quotes[cursor], True)
                if levels:
                    peak = max(peak, levels[0][0])
                cursor += 1
            q = as_of(quotes, now, 15)
            previous = as_of(quotes, now - 30, 15)
            before = as_of(quotes, now - 60, 15)
            levels = executable(market, code, q, True)[0] if q else ()
            if not levels or not previous or not 0 <= previous.volume <= q.volume or q.volume <= 0:
                observations.append(None)
                continue
            bid = levels[0][0]
            asks = side_levels(q.asks, False)
            buy = sum(n for _, n in levels)
            sell = sum(n for _, n in asks)
            last = q.volume - previous.volume
            prior = before.volume if before else info['shares']
            earlier = previous.volume - prior if prior is not None and 0 <= prior <= previous.volume else None
            acceleration = (last - earlier) / max(1, last + earlier) if earlier is not None else 0
            live = [(bid / ref - 1) / .03,
                    (bid / previous.price - 1) / .01 if previous.price > 0 else 0,
                    (bid / peak - 1) / .02, log2(1 + last / row['typical_shares'] * 100),
                    acceleration, (bid * q.volume / q.amount - 1) / .02 if q.amount > 0 else 0,
                    (buy - sell) / (buy + sell)]
        observations.append([min(3, max(-3, v)) for v in fixed + live])
    return info, observations


def exit_order(market, code, shares, start, settings):
    tape = market.tapes.get(code)
    trade = dict(code=code, remaining=shares, sales=[], ready=clock(start))
    if not tape:
        trade['status'] = 'suspended' if market.halted(code, start) else 'missing_replay'
        return trade
    first = bisect_left(tape.exits, start, key=SECOND)
    stop = bisect_right(tape.exits, model.CUTOFF, key=SECOND)
    available = attempts(tape.exits[first:stop], start, settings.freshness)
    trade['status'] = sell_quotes(market, trade, settings, tape, start, available)
    if not trade['remaining']:
        trade['proceeds'] = sum(s['cash_delta_fen'] for s in trade['sales'])
    return trade


def example(market, row, bar, trades, settings):
    code = row['code']
    value = row['value_fen']
    shares, remainder = divmod(value, row['close_fen'])
    if remainder or shares <= 0 or shares % 100 or market.reference(code) != row['next_reference_fen']:
        raise ValueError(f'{market.day} {code} 名额股数或除权前收不符')
    info, x = features(market, row, bar)
    starts = {model.ready_time(i) for i in range(len(model.DECISIONS))} | {model.FORCE}
    orders = {t: exit_order(market, code, shares, t, settings) for t in sorted(starts)}
    end = orders[model.FORCE].get('proceeds')
    diffs = []
    for i in range(len(x)):
        cash = orders[model.ready_time(i)].get('proceeds')
        diffs.append((cash - end) / value if cash is not None and end is not None else None)
    # Keep the exact fills for the original account sizes, including slower reaction times.
    executions = {}
    if trades:
        starts.update(model.ready_time(i, 60) for i in range(len(x)))
        for trade in trades:
            fixed = forward_exits.sell(market, trade, settings, '0955')
            if fixed.get('net_fen') != trade.get('net_fen') or fixed['remaining'] != trade['remaining']:
                raise ValueError(f'{market.day} {code} 上轮 09:55 损益不符')
            size = trade['buy']['shares']
            if size not in executions:
                fills = {}
                for start in sorted(starts):
                    sale = orders.get(start) if shares == size else None
                    fills[clock(start)] = sale or exit_order(market, code, size, start, settings)
                executions[size] = fills
    return dict(code=code, auction=info, shares=shares, value=value, x=x, y=diffs, executions=executions,
                forced_status=orders[model.FORCE]['status'], forced_remaining=orders[model.FORCE]['remaining'])


def build(engine, pool, report):
    if report['primary'] != forward.BASE:
        raise ValueError('需要 forward 的逐日合并报告')
    settings = paired.report_settings(report)
    samples = report['samples']
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, date.fromisoformat(samples[0]['date']), date.fromisoformat(samples[-1]['date']), False)
    targets = defaultdict(list)
    ledgers = {}
    for name in forward_exits.MODELS:
        ledgers[name] = [t for t in report['accounts'][name + '_0955_base']['trades'] if t['buy']]
        for trade in ledgers[name]:
            targets[trade['date'], trade['code']].append(trade)
    panel = []
    for i, (day, due, sample) in enumerate(zip(days[:-1], days[1:], samples, strict=True)):
        if str(day) != sample['date'] or str(due) != sample['due']:
            raise ValueError('信号与次日交易日历错位')
        rows = [r for r in sample['records'] if r['daily'] and r['value_fen'] is not None]
        codes = {r['code'] for r in rows}
        part = dict(date=str(day), due=str(due), rows=[])
        panel.append(part)
        if not rows:
            continue
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            bars = {code: bar for code, *bar in conn.execute(QUERY, dict(day=day, codes=sorted(codes)))}
            previous = {k: v[3] for k, v in bars.items()}
            market = load_market(conn, pool, due, codes, settings, subset=codes,
                                 previous=previous, include_opening=True)
        part['coverage'] = market.coverage
        for row in rows:
            code = row['code']
            orders = targets.pop((str(day), code), [])
            part['rows'].append(example(market, row, bars[code], orders, settings))
        if (i + 1) % 20 == 0:
            print(f'{due} 完成 {i + 1} 个早盘', file=sys.stderr, flush=True)
    if targets:
        raise ValueError('实际买入与独立名额未能配对')
    return dict(summary=dict(days=len(panel), slots=sum(len(d['rows']) for d in panel)),
                days=panel, ledgers=ledgers, settings=report['settings'], split=report['split'])


if __name__ == '__main__':
    paired.run(build, __doc__, 'forward')
