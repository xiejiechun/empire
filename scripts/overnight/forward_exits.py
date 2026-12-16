"""以原账户实际买入的数量复核不同早盘退出时点。"""
import json
from collections import defaultdict
from dataclasses import replace
from datetime import date

from sqlalchemy import bindparam, text

from . import forward, paired, reclaim
from .auction import AuctionAccount
from .replay import calendar, load_market

MODELS = ('breadth', 'open35', 'below')
EXITS = ('0935', '0945', '0955', 'bid30', 'bid60', 'confirmed')


def sell(market, trade, settings, policy):
    if str(market.day) != str(trade['due']):
        raise ValueError('退出必须为下一交易日')
    if policy in ('bid30', 'bid60'):
        account = reclaim.BidTargetAccount(replace(settings, reaction=int(policy[-2:])), '0955')
    else:
        account = AuctionAccount(settings, policy)
    code, buy = trade['code'], trade['buy']
    position = dict(code=code, due=market.day, buy=buy, sales=[], remaining=buy['shares'],
                    mark_fen=buy['levels_fen'][0][0], dividend_fen=0)
    account.holdings[code] = position
    account.cash += buy['cash_delta_fen']
    account.morning(market)
    return {k: v for k, v in position.items() if k not in ('code', 'buy', 'due')}


def summarize(rows):
    result = {}
    for policy in EXITS:
        sales = [r['exits'][policy] for r in rows]
        known = [s['net_fen'] for s in sales if 'net_fen' in s]
        deltas = [s['net_fen'] - r['exits']['0955']['net_fen'] for s, r in zip(sales, rows, strict=True)
                  if 'net_fen' in s and 'net_fen' in r['exits']['0955']]
        result[policy] = dict(bought=len(rows), sold=len(known), wins=sum(v > 0 for v in known),
                              triggers=sum('trigger_time' in s for s in sales),
                              net_fen=sum(known) if len(known) == len(rows) else None,
                              improvement_fen=sum(deltas) if len(deltas) == len(rows) else None,
                              better=sum(v > 0 for v in deltas), worse=sum(v < 0 for v in deltas),
                              gains_fen=sum(v for v in known if v > 0), losses_fen=sum(v for v in known if v < 0))
    return result


def replay(engine, pool, report):
    if report['primary'] != forward.BASE:
        raise ValueError('需要 forward 合并池报告')
    settings = paired.report_settings(report)
    samples = report['samples']
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, date.fromisoformat(samples[0]['date']), date.fromisoformat(samples[-1]['date']), False)
    pairs = {str(d): due for d, due in zip(days[:-1], days[1:], strict=True)}
    if list(pairs) != [s['date'] for s in samples] or any(str(pairs[s['date']]) != s['due'] for s in samples):
        raise ValueError('原信号和交易日历错位')
    orders = defaultdict(list)
    rows = {model: [] for model in MODELS}
    for model in MODELS:
        for trade in report['accounts'][model + '_0955_base']['trades']:
            if trade['buy']:
                orders[trade['date']].append((model, trade))
    query = text('SELECT unified_code,close FROM yuanhang_daily_price '
                 'WHERE trade_date=:day AND unified_code IN :codes AND volume_shares>0')
    query = query.bindparams(bindparam('codes', expanding=True))
    for day, items in sorted(orders.items()):
        codes = {t['code'] for _, t in items}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            previous = dict(conn.execute(query, dict(day=day, codes=sorted(codes))).all())
            market = load_market(conn, pool, pairs[day], codes, settings, subset=codes, previous=previous)
        for model, trade in items:
            exits = {name: sell(market, trade, settings, name) for name in EXITS}
            fixed = json.loads(json.dumps(exits['0955']))
            if any(fixed.get(k) != trade.get(k) for k in ('status', 'sales', 'remaining', 'net_fen')):
                raise ValueError(f'{day} 原 09:55 退出复算不一致')
            rows[model].append(dict(date=day, due=trade['due'], code=trade['code'], buy=trade['buy'], exits=exits))
    return dict(trades=rows, summary={k: summarize(values) for k, values in rows.items()})


if __name__ == '__main__':
    paired.run(replay, __doc__, 'forward 合并池')
