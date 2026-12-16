"""按固定名额重放 14:50 强势股、收盘委托和下一交易日各卖点。"""
import argparse
import sys
from datetime import date
from decimal import Decimal

from . import adaptive_model as timing
from . import adaptive_panel, candles, forward, forward_exits, paired, path_outcomes, patterns
from .auction import AuctionAccount
from .portfolio import clock
from .replay import Settings, calendar, load_market


def ordinary_limits(market):
    """Explicit research assumptions for the earlier diagnostic only."""
    for exchange, board, pct in (('SH', 'MAIN', 10), ('SZ', 'MAIN', 10), ('SH', 'STAR', 20),
                                 ('SZ', 'CHINEXT', 20), ('BJ', 'ALL', 30)):
        key = ('limit_rules', exchange, board, 'limit_ratio')
        market.rates.setdefault(key, Decimal(pct) / 100)


def strong(rows, opening_floor_bps=300):
    return [r for r in rows if r['daily'] and r['price_fen'] < r['upper_fen']
            and r['price_fen'] * 100 >= r['reference_fen'] * 107
            and r['prices'][0] * 10000 >= r['reference_fen'] * (10000 + opening_floor_bps)]


def afternoon(market, sample, settings, due, *, verify, opening_floor_bps=300):
    rows = [r for r in sample['records'] if r['daily']]
    candidates = strong(rows, opening_floor_bps)
    _, checks = candles.submission(market, {'observed': candidates}, settings)
    bought = {}
    for row in rows:
        code = row['code']
        if row['price_fen'] != market.tapes[code].anchors[-1].price or row['upper_fen'] != market.limits(code)[1]:
            raise ValueError(f'{market.day} {code} 冻结价或限价变化')
        if code in checks:
            known_check = row['prices'][0] * 100 >= row['reference_fen'] * 103
            if verify and known_check and row['accepted'] != checks[code]['accepted']:
                raise ValueError(f'{market.day} {code} 复核变化')
            row['check'] = checks[code]
        # Independent simulated slots also supply the next morning's peer universe.
        account = AuctionAccount(settings, '0955')
        account.enter(market, [row], due)
        trade = account.orders[0]
        buy = trade['buy']
        if verify and row['value_fen'] != (buy and buy['value_fen']):
            raise ValueError(f'{market.day} {code} 固定名额买入金额变化')
        if code in checks:
            row['order'] = trade
        if buy:
            row['value_fen'] = buy['value_fen']
            row['close_fen'] = buy['levels_fen'][0][0]
            bought[code] = row
    return candidates, bought


def pending_conversion(market, sample, bar):
    """A conversion ratio alone cannot prove when the extra shares can be sold."""
    code = sample['code']
    shares = sample['value_fen'] // sample['close_fen']
    info, x = adaptive_panel.features(market, sample, bar)
    if 'order' in sample:
        starts = {timing.FORCE}
        for delay in (30, 60):
            starts.update(timing.ready_time(i, delay) for i in range(len(x)))
        unknown = dict(status='share_action_unknown', remaining=shares, sales=[])
        sample['executions'] = {shares: {clock(t): unknown for t in sorted(starts)}}
    return dict(code=code, shares=shares, value=sample['value_fen'], auction=info, x=x, y=[None] * len(x),
                forced_status='share_action_unknown', forced_remaining=shares)


def settle(market, holdings, bars, settings):
    results = []
    for code, sample in holdings.items():
        reference = market.reference(code)
        if sample.get('next_reference_fen', reference) != reference:
            raise ValueError(f'{market.day} {code} 次晨参考前收不符')
        sample['next_reference_fen'] = reference
        action = market.actions.get(code)
        if action and (action[1] or action[2]):
            results.append(pending_conversion(market, sample, bars[code]))
            continue
        trades = []
        if 'order' in sample:
            order = sample['order']
            legacy = forward_exits.sell(market, order, settings, '0955')
            if 'net_fen' in sample and (legacy.get('net_fen') != sample['net_fen']
                                       or legacy['remaining'] != sample['remaining']):
                raise ValueError(f'{market.day} {code} 原成交无法复现')
            order.update(dividend_fen=legacy['dividend_fen'], remaining=legacy['remaining'],
                         net_fen=legacy.get('net_fen'))
            trades.append(order)
        item = adaptive_panel.example(market, sample, bars[code], trades, settings)
        if trades:
            sample['executions'] = item.pop('executions')
        results.append(item)
    return results


def candidate(market, row, settings):
    names = ('code', 'price_fen', 'reference_fen', 'upper_fen', 'prices', 'volumes', 'typical_shares',
             'daily', 'check', 'order', 'executions')
    result = {k: row[k] for k in names if k in row}
    code = row['code']
    result['morning'] = dict(**patterns.outcome(market, code, 'reference'),
                             **path_outcomes.morning(market.tapes.get(code), settings.freshness))
    return result


def source_days(engine, report, earlier, historical=None):
    samples = report['samples']
    if earlier:
        start, end = historical or (date(2026, 4, 1), date(2026, 7, 3))
    else:
        start, end = date.fromisoformat(samples[0]['date']), date.fromisoformat(samples[-1]['date'])
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, start, end, False)
    if earlier:
        if str(days[-1]) > samples[0]['date']:
            raise ValueError('早期区间与原信号重叠')
        ranks = forward.new_universes(engine, start, end)
        codes = set().union(*(set(v) for v in ranks.values()))
    else:
        if [str(d) for d in days[:-1]] != [s['date'] for s in samples]:
            raise ValueError('原信号日期不完整')
        ranks = {}
        codes = {r['code'] for s in samples for r in s['records'] if r['daily']}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        timeline, prices, actions, digest = candles.daily_window(conn, days, codes)
    return days, ranks, timeline, prices, actions, digest


def build(engine, pool, report, *, earlier, historical=None, opening_floor_bps=300):
    earlier = earlier or bool(historical)
    settings = paired.report_settings(report)
    if report['primary'] != forward.BASE or settings != Settings(auction=True, reaction=30):
        raise ValueError('需要原规则的完整 forward 回放')
    days, ranks, timeline, prices, actions, digest = source_days(engine, report, earlier, historical)
    output = []
    coverage = []
    holdings = {}
    for i, day in enumerate(days):
        final = i == len(days) - 1
        prior = timeline[i:i + candles.WINDOW]
        observe = set(holdings)
        if i:
            observe.update(row['code'] for row in output[-1]['candidates'])
        codes = observe.copy()
        if not final:
            if earlier:
                codes.update(ranks[day])
            else:
                sample = report['samples'][i]
                if sample['due'] != str(days[i + 1]) or sample['history_end'] != str(prior[-1]):
                    raise ValueError(f'{day} 历史日或配对日期错误')
                codes.update(r['code'] for r in sample['records'] if r['daily'])
        previous = {k: prices[prior[-1], k][3] for k in codes if (prior[-1], k) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, observe, settings, subset=codes,
                                 previous=previous, observe_only=earlier, include_opening=True)
        if earlier:
            ordinary_limits(market)
        coverage.append(market.coverage)
        if i:
            bars = {k: prices[prior[-1], k] for k in holdings}
            output[-1]['rows'] = settle(market, holdings, bars, settings)
            output[-1]['candidates'] = [candidate(market, row, settings) for row in output[-1]['candidates']]
        if final:
            break
        if earlier:
            sample = forward.fresh_sample(market, ranks[day], settings, prior, prices, actions)
            coverage[-1]['selection'] = sample['selection']
        candidates, holdings = afternoon(market, sample, settings, days[i + 1], verify=not earlier,
                                         opening_floor_bps=opening_floor_bps)
        if not earlier:
            original = report['signals'][i]['frozen']['breadth']
            first = sorted(strong(candidates), key=lambda r: (-r['gain'], r['code']))[:1] if sample['market']['active'] else []
            if [r['code'] for r in first] != [r['code'] for r in original]:
                raise ValueError(f'{day} 原目标不符')
        output.append(dict(date=day, due=days[i + 1], history_end=prior[-1],
                           market=sample['market'], candidates=candidates))
        if i % 5 == 0:
            print(f'{day} 已核对 {i + 1}/{len(days) - 1} 个交易日', file=sys.stderr, flush=True)
    summary = dict(days=len(output), candidates=sum(len(d['candidates']) for d in output),
                   slots=sum(len(d['rows']) for d in output), assumed_limits=earlier, opening_floor_bps=opening_floor_bps)
    return dict(summary=summary, days=output, coverage=coverage, daily_sha256=digest, settings=report['settings'])


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--opening-floor-bps', type=int, choices=(200, 300), default=300,
                         help='09:35 选股门槛，200 用于 threshold_entry 入池分档研究')
    periods = options.add_mutually_exclusive_group()
    periods.add_argument('--earlier', action='store_true', help='单独检查 2026-04-01 至 07-03，使用普通限价假设')
    periods.add_argument('--historical', nargs=2, type=date.fromisoformat, metavar=('START', 'END'),
                         help='另选早期信号日区间，含预热期，使用普通限价假设')
    paired.run(build, __doc__, 'forward', options=options)
