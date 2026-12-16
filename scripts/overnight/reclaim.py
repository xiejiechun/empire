"""早盘回落后的自然筛选、历史启用和买一触及 3% 后延迟卖出。"""
import argparse
import json
import sys
from collections import deque
from dataclasses import replace
from datetime import date
from pathlib import Path
from statistics import fmean
from time import perf_counter

from . import (
    candles,
    local_factors,
    local_study,
    multiday,
    paired,
    paths,
    reclaim_factors,
    risk,
    setup_study,
    shape_transfer,
)
from .auction import AuctionAccount, attempts, scenarios
from .path_outcomes import mean_known
from .portfolio import clock, executable, sell_quotes
from .reclaim_panel import PLAN, POOLS
from .replay import MORNING_END, OPEN, calendar
from .shape_panel import load_day

MODELS = ('fade', 'half', 'flow', 'below', 'rolling', 'timed')
PRIMARY = 'flow_0955_base'
EXITS = ('0955_base', '0955_slip', '0935_base', 'bid3_base', 'bid3_slow')


def flow(row):
    flags = row['reclaim']['flags']
    return flags['half'] and flags['up_volume'] is True


def activation(history, budget):
    baseline, daily_returns, hits = [], [], []
    for sample in history:
        returns = []
        for row in sample['records']:
            label = multiday.outcome(row, 3)
            baseline.append(label)
            net = paths.slot_return(row, budget)
            if flow(row) and label is not None and net is not None:
                returns.append(net)
                hits.append(label)
        if returns:
            daily_returns.append(fmean(returns))
    base = mean_known(baseline)['mean']
    rate = mean_known(hits)['mean']
    net = fmean(daily_returns) if daily_returns else None
    enabled = len(hits) >= 20 and len(daily_returns) >= 5 and net > 0 and rate >= base
    return dict(active=enabled, days=len(daily_returns), n=len(hits), rate=rate, baseline=base, net=net)


def select(rows, enabled):
    if len(rows) != len({r['code'] for r in rows}) or any(r['price_fen'] >= r['upper_fen'] for r in rows):
        raise ValueError('有重复或涨停股票')
    ranked = sorted(rows, key=lambda r: (-r['gain'], r['code']))
    half = [r for r in ranked if r['reclaim']['flags']['half']]
    main = [r for r in half if flow(r)]
    below = [r for r in main if r['reclaim']['flags']['more'] and r['reclaim']['flags']['below']]
    sets = dict(fade=ranked, half=half, flow=main, below=below,
                rolling=main if enabled else [], timed=ranked if main else [])
    passed = {m: [r['code'] for r in sets[m]] for m in MODELS}
    frozen = {m: [{k: r[k] for k in ('code', 'price_fen', 'gain')} for r in sets[m][:1]] for m in MODELS}
    return passed, frozen


def walk(samples, budget):
    history = deque(maxlen=paths.WINDOW)
    signals = []
    for s in samples:
        if not s['date'] < s['due'] or (history and history[-1]['due'] != s['date']):
            raise ValueError('训练结算日与当前交易日不连续')
        if len(history) == paths.WINDOW:
            start = perf_counter()
            gate = activation(history, budget)
            passed, frozen = select(s['records'], gate['active'])
            signals.append(dict(date=s['date'], due=s['due'], training_start=history[0]['date'],
                                training_end=history[-1]['date'], training_due=history[-1]['due'],
                                enabled=gate, comparable=s['comparable'], complete=len(s['records']),
                                passed=passed, frozen=frozen, seconds=perf_counter() - start))
        history.append(s)
    return signals


class BidTargetAccount(AuctionAccount):
    """First observed executable bid, followed by a separate delayed sweep."""

    def liquidate(self, market, trade):
        code = trade['code']
        tape = market.tapes.get(code)
        reference = market.reference(code)
        if tape and reference:
            for q in tape.exits:
                if q.second >= MORNING_END:
                    break
                if q.second < OPEN:
                    continue
                bids, _ = executable(market, code, q, True)
                if bids and bids[0][0] * 100 >= reference * 103:
                    start = q.second + self.settings.reaction
                    trade.update(trigger_time=clock(q.second), trigger_bid_fen=bids[0][0],
                                 trigger_ref_fen=reference, ready=clock(start), exit_reason='bid3')
                    quotes = attempts(tape.exits, start, self.settings.freshness)
                    return sell_quotes(market, trade, self.settings, tape, start, quotes)
        return super().liquidate(market, trade)


def accounts_for(settings):
    cases = scenarios(settings)
    cases['slow'] = replace(settings, reaction=60)
    books = {}
    for m in MODELS:
        for suffix in EXITS:
            policy, case = suffix.split('_')
            if policy == 'bid3':
                account = BidTargetAccount(cases[case], '0955')
            else:
                account = AuctionAccount(cases[case], policy)
            books[f'{m}_{suffix}'] = account
    return books


def replay(engine, pool, panel, signals, settings):
    main = signals['extension']
    codes = set().union(*(shape_transfer.chosen(s) for series in signals.values() for s in series))
    start, end = (date.fromisoformat(s['date']) for s in (main[0], main[-1]))
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, start, end, False)
        timeline, prices, _, _ = candles.daily_window(conn, days, codes)
    books = {g: accounts_for(settings) for g in POOLS}
    prior_targets, coverage = set(), []
    for i, day in enumerate(days):
        held = set().union(*(a.holdings for group in books.values() for a in group.values()))
        targets = set()
        if i < len(main):
            for series in signals.values():
                targets.update(shape_transfer.chosen(series[i]))
        requested = targets | prior_targets | held
        prior = timeline[i + candles.WINDOW - 1]
        previous = {c: prices[prior, c][3] for c in requested if (prior, c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market, versions, opening = load_day(conn, pool, day, held | prior_targets,
                                                 requested, previous, settings, False)
        expected = panel['audit']['replay_hashes'][str(day)]
        if any(versions.get(c) != expected.get(c) for c in targets | prior_targets):
            raise ValueError(f'{day} 五档版本变化')
        coverage.append(market.coverage)
        for g, accounts in books.items():
            series = signals[g]
            samples = panel['groups'][g]
            if i:
                last = series[i - 1]
                observed = local_study.observe(market, shape_transfer.chosen(last))
                for r in samples[i + paths.WINDOW - 1]['records']:
                    c = r['code']
                    if c in observed and (opening.get(c) != r['open_fen'] or market.reference(c) != r['next_reference_fen']
                                          or any(r[k] != v for k, v in observed[c].items())):
                        raise ValueError(f'{day} {c} 次日价格或标签变动')
                last['next_observations'] = observed
                shadows = {k for k in accounts if '_bid3_' in k or '_0935_' in k}
                risk.settle(market, accounts, shadows=shadows)
            if i < len(series):
                shape_transfer.enter(market, series[i], samples[i + paths.WINDOW], accounts, settings, days[i + 1])
        prior_targets = targets
        if (i + 1) % 10 == 0:
            print(f'{day} replay {i + 1}/{len(days)}', file=sys.stderr, flush=True)
    return {g: {k: a.report() for k, a in accounts.items()} for g, accounts in books.items()}, coverage


def paired_sales(account, *, triggered):
    trades = [t for t in account['trades'] if t['buy'] and (not triggered or 'trigger_time' in t)]
    deltas = [t['net_fen'] - t['fixed_0955']['net_fen'] for t in trades
              if 'net_fen' in t and 'net_fen' in t['fixed_0955']]
    return dict(n=len(trades), known=len(deltas), improved=sum(v > 0 for v in deltas),
                worse=sum(v < 0 for v in deltas), difference_fen=sum(deltas) if len(trades) == len(deltas) else None)


def compare_days(accounts, settings, selected):
    # The replay ledger holds date objects until serialization. The input panel is JSON.
    due_dates = [dict(due=date.fromisoformat(s['due'])) for s in selected]
    report = dict(accounts=accounts, settings=settings, samples=due_dates)
    return setup_study.paired_blocks(setup_study.factors(report, 'flow'),
                                     setup_study.factors(report, 'timed'))


def study(engine, pool, analysis, *, samples):
    if (analysis['primary'] != 'reclaim_factors' or analysis['panel_sha256'] != local_factors.digest(samples)
            or analysis['hypotheses'] != local_factors.digest(PLAN)):
        raise ValueError('请先用相同样本生成单因子报告')
    panel = json.loads(samples.read_bytes())
    reclaim_factors.prepare(panel)
    settings = paired.report_settings(panel)
    budget = settings.capital * 100 // settings.count
    signals = {g: walk(panel['groups'][g], budget) for g in POOLS}
    accounts, coverage = replay(engine, pool, panel, signals, settings)
    results = {}
    for g in POOLS:
        selected = panel['groups'][g][paths.WINDOW:]
        stats = local_study.statistics(accounts[g], signals[g], settings, panel['split'])
        counts = {}
        for m in MODELS:
            counts[m] = local_study.funnel(signals[g], selected, m)
            counts[m].update(shape_transfer.orders(accounts[g][m + '_0955_base']))
        paired_exits = {k: paired_sales(a, triggered='_bid3_' in k) for k, a in accounts[g].items()
                        if '_bid3_' in k or '_0935_' in k}
        paired_days = compare_days(accounts[g], panel['settings'], selected)
        results[g] = dict(signals=signals[g], accounts=accounts[g], stats=stats, funnel=counts,
                          paired_exits=paired_exits, paired_days=paired_days)
    return dict(primary=PRIMARY, settings=panel['settings'], split=panel['split'], groups=results,
                coverage=coverage, panel_sha256=analysis['panel_sha256'],
                summary=results['extension']['stats'][PRIMARY]['full'])


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--samples', type=Path, required=True)
    paired.run(study, __doc__, 'reclaim_factors', options=options)
