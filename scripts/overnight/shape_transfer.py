"""跨池滚动验证缩量后放量、两个局部组合及相同交易日的对照。"""
import argparse
import json
import sys
from collections import deque
from dataclasses import replace
from datetime import date
from pathlib import Path
from statistics import fmean
from time import perf_counter

from . import candles, cohorts, local_factors, local_study, multiday, paired, paths, risk, strength
from .auction import AuctionAccount, scenarios
from .path_outcomes import mean_known
from .replay import calendar
from .shape_panel import PLAN, POOLS, load_day

MODELS = ('rolling', 'dry', 'support', 'fade', 'gain', 'timed')
PRIMARY = 'rolling_0955_base'
EXITS = ('0955_base', '0955_slip', 'confirmed_base', 'confirmed_slow')


def activation(history, budget):
    labels, hits, returns, dates = [], [], [], set()
    for sample in history:
        for row in sample['records']:
            outcome = multiday.outcome(row, 3)
            labels.append(outcome)
            net = paths.slot_return(row, budget)
            if row['shape']['flags']['dry_expand'] and outcome is not None and net is not None:
                hits.append(outcome)
                returns.append(net)
                dates.add(sample['date'])
    base = mean_known(labels)
    net = fmean(returns) if returns else None
    rate = fmean(hits) if hits else None
    # Compare 3 percentage points using integer counts at the boundary.
    lift = sum(hits) * base['known'] - labels.count(True) * len(hits)
    active = (len(hits) >= 20 and len(dates) >= 5 and net > 0
              and lift * 100 >= 3 * base['known'] * len(hits))
    return dict(active=active, n=len(hits), days=len(dates), rate=rate, net=net, baseline=base['mean'])


def select(rows, enabled):
    if len({r['code'] for r in rows}) != len(rows) or any(r['price_fen'] >= r['upper_fen'] for r in rows):
        raise ValueError('信号集合有重复或已涨停股票')
    gain = sorted(rows, key=lambda r: (-r['gain'], r['code']))
    dry = [r for r in gain if r['shape']['flags']['dry_expand']]
    rolling = dry if enabled else []
    groups = dict(rolling=rolling, dry=dry, gain=gain, timed=gain if rolling else [],
                  support=[r for r in dry if r['shape']['flags']['pm_strength']],
                  fade=[r for r in dry if r['shape']['flags']['morning_fade']])
    passed = {m: [r['code'] for r in groups[m]] for m in MODELS}
    frozen = {m: [{k: r[k] for k in ('code', 'price_fen', 'gain')} for r in groups[m][:1]]
              for m in MODELS}
    return passed, frozen


def walk(samples, budget):
    history = deque(maxlen=paths.WINDOW)
    signals = []
    for s in samples:
        if not s['date'] < s['due'] or (history and history[-1]['due'] != s['date']):
            raise ValueError('预测日期或训练结算日不连续')
        if len(history) == paths.WINDOW:
            start = perf_counter()
            enabled = activation(history, budget)
            passed, frozen = select(s['records'], enabled['active'])
            signals.append(dict(date=s['date'], due=s['due'], training_start=history[0]['date'],
                                training_end=history[-1]['date'], training_due=history[-1]['due'],
                                enabled=enabled, complete=len(s['records']), passed=passed, frozen=frozen,
                                seconds=perf_counter() - start))
        history.append(s)
    return signals


def accounts_for(settings):
    cases = scenarios(settings)
    cases['slow'] = replace(settings, reaction=60)
    accounts = {}
    for model in MODELS:
        for suffix in EXITS:
            policy, case = suffix.split('_')
            accounts[f'{model}_{suffix}'] = AuctionAccount(cases[case], policy)
    return accounts


def chosen(signal):
    return {r['code'] for items in signal['frozen'].values() for r in items}


def enter(market, signal, sample, accounts, settings, following):
    requested = chosen(signal)
    for row in sample['records']:
        if row['code'] in requested:
            strength.verify_signal(market, row)
    picks, checks = candles.submission(market, signal['frozen'], settings)
    expected = {r['code']: r['check'] for r in sample['records'] if r['code'] in requested}
    if checks != expected or str(following) != signal['due'] or str(market.day) != signal['date']:
        raise ValueError('日期或竞价复核变化')
    signal.update(checks=checks, picks=picks)
    for key, account in accounts.items():
        account.enter(market, picks[key.rsplit('_', 2)[0]], following)


def replay(engine, pool, panel, signals, settings):
    all_signals = signals['transfer']
    names = set().union(*(chosen(s) for series in signals.values() for s in series))
    start, end = (date.fromisoformat(s['date']) for s in (all_signals[0], all_signals[-1]))
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, start, end, False)
        timeline, prices, _, _ = candles.daily_window(conn, days, names)
    accounts = {k: accounts_for(settings) for k in POOLS}
    coverage = []
    for i, day in enumerate(days):
        held = set().union(*(a.holdings for group in accounts.values() for a in group.values()))
        previous_targets = set().union(*(chosen(ss[i - 1]) for ss in signals.values())) if i else set()
        current = set().union(*(chosen(ss[i]) for ss in signals.values())) if i < len(all_signals) else set()
        requested = held | previous_targets | current
        prior = timeline[i + candles.WINDOW - 1]
        previous = {c: prices[prior, c][3] for c in requested if (prior, c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market, versions, _ = load_day(conn, pool, day, held | previous_targets, requested,
                                           previous, settings, False)
        expected = panel['audit']['replay_hashes'][str(day)]
        for code in previous_targets | current:
            if versions.get(code) != expected.get(code):
                raise ValueError(f'{day} {code} 五档版本发生变化')
        coverage.append(market.coverage)
        for group in POOLS:
            books = accounts[group]
            series = signals[group]
            if i:
                yesterday = series[i - 1]
                yesterday['next_observations'] = local_study.observe(market, chosen(yesterday))
                risk.settle(market, books, shadows={k for k in books if '_confirmed_' in k})
            if i < len(series):
                sample = panel['groups'][group][i + paths.WINDOW]
                enter(market, series[i], sample, books, settings, days[i + 1])
        if (i + 1) % 10 == 0:
            print(f'{day} replay {i + 1}/{len(days)}', file=sys.stderr, flush=True)
    return {k: {m: a.report() for m, a in books.items()} for k, books in accounts.items()}, coverage


def stability(stats):
    item = stats[PRIMARY]
    full = item['full']
    return dict(early=item['early']['net'] > 0, later=item['later']['net'] > 0,
                ex_best_three=full['without_three'] > 0, slip=stats['rolling_0955_slip']['full']['net'] > 0,
                all_sold=full['sold'] == full['bought'] > 0,
                beats_timed=full['net'] > stats['timed_0955_base']['full']['net'])


def orders(account):
    approved = len(account['trades'])
    submitted = sum(t.get('auction', {}).get('requested', 0) > 0 for t in account['trades'])
    bought = account['summary']['bought']
    return dict(approved=approved, submitted=submitted, bought=bought,
                fill_rate=bought / submitted if submitted else None)


def early_sales(account):
    # Missing tapes have no exit decision. Count only observed pullback triggers.
    return cohorts.paired_exits(dict(trades=[t for t in account['trades'] if 'trigger_time' in t]))


def study(engine, pool, analysis, *, samples):
    if (analysis['primary'] != 'shape_factors' or analysis['panel_sha256'] != local_factors.digest(samples)
            or analysis['hypotheses'] != local_factors.digest(PLAN)):
        raise ValueError('必须使用相同登记和样本的单因子结果')
    panel = json.loads(samples.read_bytes())
    settings = paired.report_settings(panel)
    budget = settings.capital * 100 // settings.count
    signals = {k: walk(panel['groups'][k], budget) for k in POOLS}
    accounts, coverage = replay(engine, pool, panel, signals, settings)
    results = {}
    for k in POOLS:
        stats = local_study.statistics(accounts[k], signals[k], settings, panel['split'])
        selected = panel['groups'][k][paths.WINDOW:]
        counts = {m: local_study.funnel(signals[k], selected, m) for m in MODELS}
        for model in MODELS:
            counts[model].update(orders(accounts[k][model + '_0955_base']))
        comparisons = {m: early_sales(a) for m, a in accounts[k].items() if '_confirmed_' in m}
        results[k] = dict(signals=signals[k], accounts=accounts[k], stats=stats, funnel=counts,
                          paired_exits=comparisons, stability=stability(stats))
    return dict(primary=PRIMARY, settings=panel['settings'], split=panel['split'], groups=results,
                coverage=coverage, panel_sha256=analysis['panel_sha256'],
                summary=results['transfer']['stats'][PRIMARY]['full'])


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--samples', type=Path, required=True)
    paired.run(study, __doc__, 'shape_factors', options=options)
