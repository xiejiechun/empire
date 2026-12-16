"""对联合回放的所有候选核对次晨十分钟完整性、竞价和逐档有效买一。"""
import sys
from datetime import date

from sqlalchemy import bindparam, text

from . import adaptive_model as timing
from . import adaptive_panel, adaptive_study, joint_panel, paired, path_outcomes, patterns
from .portfolio import clock, executable
from .replay import MORNING_END, OPEN, Settings, calendar, load_market, valid_price

LEVELS = (*range(200, 601, 50), 800)
PREVIOUS = text('SELECT p.unified_code,p.close FROM yuanhang_daily_price p '
                'WHERE p.trade_date=:day AND p.unified_code IN :codes AND p.volume_shares>0 '
                f'AND {valid_price("p")}').bindparams(bindparam('codes', expanding=True))


def reached(price, reference, level):
    return price * 10000 >= reference * (10000 + level)


def labels(peak, reference, complete):
    if not reference or not peak:
        return dict.fromkeys(LEVELS)
    return {k: True if reached(peak, reference, k) else (False if complete else None) for k in LEVELS}


def first_bids(market, code, reference, tape):
    first = {}
    if not tape or not reference:
        return first
    for quote in tape.exits:
        if quote.second >= MORNING_END:
            break
        if quote.second < OPEN or not quote.bids:
            continue
        if not reached(quote.bids[0][0], reference, LEVELS[len(first)]):
            continue
        bids, _ = executable(market, code, quote, True)
        if not bids:
            continue
        price = bids[0][0]
        for level in LEVELS[len(first):]:
            if not reached(price, reference, level):
                break
            first[level] = dict(second=quote.second, price_fen=price)
        if len(first) == len(LEVELS):
            break
    return first


def replay_orders(market, row, first, settings):
    order = row['order']
    if not row['check']['accepted'] or not order['buy']:
        return {}
    shares = order['buy']['shares']
    forced = row['executions'][str(shares)][clock(timing.FORCE)]
    if forced['status'] == 'share_action_unknown':
        return {str(v['second'] + delay): forced for v in first.values() for delay in (30, 60)}
    starts = {t['second'] + delay for t in first.values() for delay in (30, 60)}
    results = {}
    for start in sorted(starts | {timing.FORCE}):
        sale = adaptive_panel.exit_order(market, row['code'], shares, start, settings)
        if start == timing.FORCE:
            updated = adaptive_study.settle_sale(order, sale, start, 'fixed', stress=False)
            if updated != adaptive_study.execute(row, order, 'force', {}):
                raise ValueError(f"{market.day} {row['code']} 原截止退出与最新回放有差异")
        else:
            results[str(start)] = sale
    return results


def observe(market, row, settings):
    code = row['code']
    tape = market.tapes.get(code)
    morning = dict(**patterns.outcome(market, code, 'reference'),
                   **path_outcomes.morning(tape, settings.freshness))
    if morning != row['morning']:
        raise ValueError(f'{market.day} {code} 早盘回放已变动，请先刷新联合面板')
    reference = morning['base_fen']
    complete = bool(tape and tape.morning_complete)
    hit = labels(morning.get('peak_fen'), reference, complete)
    if hit[300] != morning['hit']:
        raise ValueError('3% 标签未复现')
    call, _ = adaptive_panel.auction(tape, reference, row['typical_shares'])
    low = call['price'] * 100 <= reference * 98 if call['price'] and reference else None
    first = first_bids(market, code, reference, tape)
    return dict(complete=complete, hit=hit, auction=call, low=low, first=first,
                orders=replay_orders(market, row, first, settings))


def build(engine, pool, report):
    days = report['days']
    settings = paired.report_settings(report)
    if settings != Settings(auction=True, reaction=30):
        raise ValueError('需使用联合回放固定名额与费用设置')
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        dates = calendar(conn, date.fromisoformat(days[0]['date']), date.fromisoformat(days[-1]['date']), False)
    if [d['date'] for d in days] != list(map(str, dates[:-1])) or [d['due'] for d in days] != list(map(str, dates[1:])):
        raise ValueError('候选信号日和下一交易日错位')
    result, coverage = [], []
    for i, day in enumerate(days):
        values = {}
        codes = {row['code'] for row in day['candidates']}
        if codes:
            with engine.connect() as conn:
                conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
                previous = dict(conn.execute(PREVIOUS, dict(day=dates[i], codes=sorted(codes))).all())
                market = load_market(conn, pool, dates[i + 1], codes, settings, subset=codes,
                                     previous=previous, observe_only=report['summary']['assumed_limits'],
                                     include_opening=True)
            if report['summary']['assumed_limits']:
                joint_panel.ordinary_limits(market)
            coverage.append(market.coverage)
            values = {r['code']: observe(market, r, settings) for r in day['candidates']}
        result.append(dict(date=day['date'], due=day['due'], observations=values))
        if i % 20 == 0:
            print(f"{day['date']} 已复核 {i + 1}/{len(days)}", file=sys.stderr, flush=True)
    samples = [v for d in result for v in d['observations'].values()]
    summary = dict(days=len(days), rows=len(samples), incomplete=sum(not v['complete'] for v in samples),
                   missing_cross=sum(v['low'] is None for v in samples))
    return dict(summary=summary, levels=LEVELS, days=result, coverage=coverage)


if __name__ == '__main__':
    paired.run(build, __doc__, 'joint_panel')
