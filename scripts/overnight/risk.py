"""Rolling opening-gap research, with an optional 14:57:40 veto."""
import sys
from dataclasses import asdict, replace
from datetime import datetime, time
from time import perf_counter

from empire.core.time import CHINA
from empire.features.market_review.screener import sessions

from . import allocation, peers
from .auction import AuctionAccount, scenarios
from .gaps import MODELS, WINDOW, OpeningHistory, confirm, daily_bars, discounted, prepare
from .patterns import outcome
from .portfolio import clock, fees
from .replay import DEADLINE, OPEN, calendar, load_market
from .validation import segment

POLICIES = ('093030', '0955', 'confirmed')
PRIMARY = 'regime_confirmed_base'
BENCHMARK = 'turnover_confirmed_base'


def opening_diagnostics(market, trade, settings):
    code = trade['code']
    result = dict(hit=outcome(market, code, 'reference')['hit'], low_open=None, below_cost=None)
    tape = market.tapes.get(code)
    if not tape or not tape.exits:
        return result
    first = None
    last = OPEN
    longest = highest = 0
    for q in tape.exits:
        if not OPEN <= q.second < DEADLINE or not q.bids or min(q.bids[0]) <= 0:
            continue
        if not first:
            first = q
        longest = max(longest, q.second - last)
        last = q.second
        highest = max(highest, q.bids[0][0])
    if first is None:
        return result
    order = trade['buy']
    cost = order['levels_fen'][0][0]
    if first.second - OPEN <= settings.freshness:
        bid = first.bids[0][0]
        result.update(first_bid_fen=bid, first_time=clock(first.second), low_open=bid * 1000 <= cost * 985)
    value = highest * order['shares']
    ceiling = value + order['cash_delta_fen'] + trade['dividend_fen']
    ceiling -= sum(fees(value, code, market, settings, True).values())
    complete = max(longest, DEADLINE - last) <= 60
    result.update(highest_bid_fen=highest, ceiling_fen=ceiling, complete=complete,
                  below_cost=ceiling <= 0 if complete or ceiling > 0 else None)
    return result


def summarize(account, initial, start, stop):
    result = segment(account, initial, start, stop)
    orders = [t for t in account['trades'] if t['buy'] and result['start'] <= t['due'] <= result['end']]
    for key in ('low_open', 'below_cost', 'hit'):
        observed = [t['diagnostics'][key] for t in orders if t['diagnostics'][key] is not None]
        result[key] = dict(count=sum(observed), known=len(observed))
    result['exposure'] = sum(t['buy']['value_fen'] for t in orders) / result['initial_fen'] / result['days']
    return result


def comparison(accounts, signals, split, settings, samples=None):
    periods = {'full': (0, len(signals))}
    if split:
        pivot = sum(s['date'] < split for s in signals)
        periods.update(early=(0, pivot), later=(pivot, len(signals)))
    result = {}
    for name, (start, end) in periods.items():
        stats = {k: summarize(a, settings.capital * 100, start, end) for k, a in accounts.items()}
        if samples is not None:
            days = [s['date'] for s in signals[start:end]]
            result[name] = dict(stats=stats, checks=allocation.checks(stats),
                                attribution=allocation.matched_capital(accounts, days),
                                tails=allocation.tails(samples[start:end]))
            continue
        primary = stats[PRIMARY]
        checks = dict(active=primary['trade_days'] * 2 >= primary['days'],
                      positive=primary['net'] > 0, beats_turnover=primary['net'] > stats[BENCHMARK]['net'],
                      without_best=primary['without_best'] > 0, stressed=stats['regime_confirmed_slip']['net'] > 0,
                      sold=primary['bought'] > 0 and primary['sold'] == primary['bought'])
        result[name] = dict(stats=stats, checks=checks)
    return result


def accounts_for(settings):
    accounts = {f'{model}_{policy}_base': AuctionAccount(settings, policy)
                for model in MODELS for policy in POLICIES}
    stress = scenarios(settings)
    for key in ('slip', 'thin'):
        accounts['regime_confirmed_' + key] = AuctionAccount(stress[key], 'confirmed')
    accounts['regime_confirmed_slow'] = AuctionAccount(replace(settings, reaction=60), 'confirmed')
    accounts['discount_confirmed_base'] = AuctionAccount(settings, 'confirmed')
    return accounts


def fixed_exit(market, trade, settings):
    """Independent shadow sale of the exact position held before the opening bell."""
    shadow = AuctionAccount(settings, '0955')
    position = dict(trade, sales=[])
    shadow.holdings[trade['code']] = position
    shadow.cash += trade['buy']['cash_delta_fen']
    shadow.morning(market)
    return {k: position[k] for k in ('status', 'sales', 'remaining', 'net_fen') if k in position}


def settle(market, accounts, *, shadows=()):
    for key, account in accounts.items():
        due = [t for t in account.holdings.values() if t['due'] == market.day]
        if key in (PRIMARY, allocation.PRIMARY) or key in shadows:
            for trade in due:
                trade['fixed_0955'] = fixed_exit(market, trade, account.settings)
        account.morning(market)
        for trade in due:
            trade['diagnostics'] = opening_diagnostics(market, trade, account.settings)


def calendar_and_history(engine, start, end, select_only, split, warmup=0):
    now = datetime.now(CHINA)
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, start, end, select_only)
        if split and (select_only or not days[0] < split <= days[-2]):
            raise ValueError('分段日必须在首个信号日后、最后一个信号日或之前')
        if datetime.combine(days[-1], time(15, 30), CHINA) > now:
            raise ValueError('最后一个回放日须已完成日终归档')
        if warmup:
            prior = sessions(conn, days[0], warmup)
            if len(prior) != warmup:
                raise ValueError('缺少历史分时学习所需的交易日历')
            days = list(reversed(prior)) + days
        seed = sessions(conn, days[0], WINDOW + 1)
        if len(seed) != WINDOW + 1:
            raise ValueError('开盘风险研究缺少日线交易日历')
    history = OpeningHistory()
    for d in reversed(seed[1:]):
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            history.advance(d, daily_bars(conn, d))
    print(f'日线预热 {seed[-1]} 至 {seed[1]} 完成', file=sys.stderr, flush=True)
    return now, days, seed[0], history


def simulate(engine, pool, start, end, settings, select_only, split=None, *, use_peers=False):
    now, days, first_previous, history = calendar_and_history(engine, start, end, select_only, split)
    factory = allocation.accounts_for if use_peers else accounts_for
    accounts = {} if select_only else factory(settings)
    samples = [] if use_peers else None
    probes, flows = {}, {}
    coverage, signals = [], []
    for i, day in enumerate(days):
        started = perf_counter()
        held = set().union(*(a.holdings for a in accounts.values()))
        held.update(code for code, a in probes.items() if a.holdings)
        previous = days[i - 1] if i else first_previous
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            history.advance(previous, daily_bars(conn, previous))
            pools, profiles = history.shortlist(day)
            codes = set().union(*pools.values())
            if use_peers:
                flows = peers.prior_flows(conn, history, day, flows)
            # Even unfilled candidates need an opening label after leaving the shortlist.
            market = load_market(conn, pool, day, held, settings,
                                 subset=codes | held | probes.keys(), previous=history.previous)
        if i:
            settle(market, accounts)
            if use_peers and not select_only:
                settle(market, probes)
                samples.append(dict(date=days[i - 1], due=day, records=allocation.observations(market, probes)))
        coverage.append(market.coverage)
        signal_start = perf_counter()
        info, picks, eligible = prepare(market, pools, profiles, settings)
        if use_peers:
            picks, rows = peers.select(market, history, codes, flows, eligible, info, picks['regime'], settings)
        info.update(history_start=history.days[0][0], history_end=previous,
                    calculation_s=round(perf_counter() - signal_start, 4))
        if not use_peers:
            info['checks_145740'] = confirm(market, picks, settings)
            picks['discount'] = discounted(market, picks['regime'], settings)
        signal = dict(**info, picks=picks)
        if select_only or i < len(days) - 1:
            signals.append(signal)
            for key, account in accounts.items():
                model = key.split('_', 1)[0]
                if model in ('weighted', 'reverse'):
                    model = 'combined'
                account.enter(market, picks[model], days[i + 1])
            if use_peers and accounts:
                probes = allocation.independent_orders(market, rows, settings, days[i + 1])
        print(f"{day} 预选 {len(codes)} 回放 {len(market.tapes)} 缺 {len(info['absent'])} "
              f"合格 {info.get('common_pool', info['volume_eligible'])} 用时 {perf_counter() - started:.1f}s",
              file=sys.stderr, flush=True)

    if not any(s['shortlist'] > len(s['absent']) for s in signals):
        raise ValueError('信号日预选池均无五档回放')
    reports = {k: a.report() for k, a in accounts.items()}
    report = dict(as_of=now.isoformat(), settings=asdict(settings), select_only=select_only, split=split,
                  primary=PRIMARY, benchmark=BENCHMARK, coverage=coverage, signals=signals, accounts=reports)
    if use_peers:
        report.update(primary=allocation.PRIMARY, benchmark=allocation.BENCHMARK, samples=samples)
    if accounts:
        report.update(comparison=comparison(reports, signals, split, settings, samples), pending=signal,
                      stress={k: asdict(a.settings) for k, a in accounts.items() if not k.endswith('_base')})
    return report


def print_report(report):
    for period, result in report.get('comparison', {}).items():
        stats = result['stats'][report['primary']]
        print(f"{period} 主方案 {stats['trade_days']}/{stats['days']} 天成交，收益 {stats['net']:+.2%}，"
              f"回撤 {stats['drawdown']:.2%}，检查 {result['checks']}")
    latest = report.get('pending') or report['signals'][-1]
    print(latest['date'], '14:50 主方案历史名单与模拟限价（元）')
    model = 'combined' if report['primary'] == allocation.PRIMARY else 'regime'
    print(' '.join(f"{r['code']} {r['limit_fen']/100:.2f}" for r in latest['picks'][model]) or '空仓')
