"""只读复核原强势股次晨行情，独立重放涨幅第一的一万元收盘委托和五档卖单。"""
import sys
from dataclasses import replace
from datetime import date

from . import adaptive_model as timing
from . import adaptive_panel, candles, joint_panel, paired, threshold_entry
from .auction import AuctionAccount
from .portfolio import clock
from .replay import Settings, calendar, cents, load_market
from .threshold_tape import PREVIOUS


def enter(market, row, settings, due):
    code = row['code']
    _, checks = candles.submission(market, {'leader': [row]}, settings)
    if checks[code] != row['check'] or market.limits(code)[1] != row['upper_fen']:
        raise ValueError(f'{market.day} {code} 收盘复核或限价变化')
    original = AuctionAccount(settings, '0955')
    original.enter(market, [row], due)
    order = original.orders[0]
    if order['buy']:
        order['buy']['levels_fen'] = [list(pair) for pair in order['buy']['levels_fen']]
    if any(order[k] != row['order'][k] for k in ('budget_fen', 'buy', 'status', 'auction')):
        raise ValueError(f'{market.day} {code} 原买入无法复现')
    small = AuctionAccount(replace(settings, count=settings.count * 2), '0955')
    small.enter(market, [row], due)
    reduced = small.orders[0]
    if reduced['buy'] and (not order['buy'] or reduced['buy']['shares'] > order['buy']['shares']):
        raise ValueError('减仓后买入股数增加')
    return reduced


def executions(market, order, settings):
    if order['due'] != market.day:
        raise ValueError('减仓卖出日期错位')
    code = order['code']
    shares = order['buy']['shares']
    action = market.actions.get(code)
    if action:
        order['dividend_fen'] = cents(action[0] * shares)
    starts = {timing.FORCE}
    for delay in (30, 60):
        starts.update(timing.ready_time(i, delay) for i in range(len(timing.DECISIONS)))
    results = {}
    for start in sorted(starts):
        if action and (action[1] or action[2]):
            sale = dict(status='share_action_unknown', remaining=shares, sales=[])
        else:
            sale = adaptive_panel.exit_order(market, code, shares, start, settings)
        results[clock(start)] = sale
    return {str(shares): results}


def observe(market, rows, slot, settings):
    for row in rows:
        code = row['code']
        morning = joint_panel.candidate(market, row, settings)['morning']
        if morning != row['morning']:
            raise ValueError(f'{market.day} {code} 次晨行情已变化')
        tape = market.tapes.get(code)
        call, _ = adaptive_panel.auction(tape, morning['base_fen'], row['typical_shares'])
        slot['cross'][code] = call['price']
        if code == slot['leader'] and row['check']['accepted'] and slot['order']['buy']:
            slot['executions'] = executions(market, slot['order'], settings)


def build(engine, pool, report):
    days = report['days']
    settings = paired.report_settings(report)
    if settings != Settings(auction=True, reaction=30):
        raise ValueError('需要原固定名额及费用设置')
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        dates = calendar(conn, date.fromisoformat(days[0]['date']), date.fromisoformat(days[-1]['date']), False)
    if [d['date'] for d in days] != list(map(str, dates[:-1])) or [d['due'] for d in days] != list(map(str, dates[1:])):
        raise ValueError('信号或结算日与交易日历不符')
    result, coverage = [], []
    pending = []
    for i, day in enumerate(dates):
        today = days[i] if i < len(days) else None
        leader = None
        if today and i >= timing.WARMUP:
            leader = threshold_entry.freeze(today, ('300',))['300']
        held = {r['code'] for r in pending}
        codes = held | {leader} if leader else held
        if codes:
            with engine.connect() as conn:
                conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
                previous = dict(conn.execute(PREVIOUS, dict(day=dates[i - 1], codes=sorted(codes))).all())
                market = load_market(conn, pool, day, held, settings, subset=codes, previous=previous,
                                     observe_only=report['summary']['assumed_limits'], include_opening=True)
            if report['summary']['assumed_limits']:
                joint_panel.ordinary_limits(market)
            coverage.append(market.coverage)
            observe(market, pending, result[-1], settings)
        if today:
            pending = joint_panel.strong(today['candidates'])
            order = None
            if leader:
                row = next(r for r in pending if r['code'] == leader)
                order = enter(market, row, settings, dates[i + 1])
            result.append(dict(date=day, due=dates[i + 1], leader=leader, order=order, cross={}))
        if i % 20 == 0:
            print(f'{day} 已复核 {i + 1}/{len(dates)}', file=sys.stderr, flush=True)
    observations = [p for r in result for p in r['cross'].values()]
    summary = dict(days=len(days), targets=sum(bool(r['leader']) for r in result),
                   candidates=len(observations), missing_cross=observations.count(None))
    return dict(summary=summary, days=result, coverage=coverage)


if __name__ == '__main__':
    paired.run(build, __doc__, 'joint_panel')
