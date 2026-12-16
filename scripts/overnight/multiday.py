"""用前 N 日完整分时和日 K 匹配历史次日冲高样本，每个交易日最多选一只。"""
import argparse
import sys
from collections import Counter, deque
from datetime import date
from math import sqrt
from statistics import fmean
from time import perf_counter

from empire.features.market_review.screener import sessions

from . import candle_study, candles, cohorts, history_paths, paired, paths, risk, strength, transfer
from .auction import AuctionAccount, scenarios
from .path_outcomes import mean_known
from .replay import PATH_CLOCKS, calendar, load_market

MODELS = ('today', 'daily', 'joint')
PRIMARY = 'joint_0955_base'


def outcome(row, target):
    reference, peak = row['next_reference_fen'], row['peak_fen']
    if not reference or not peak:
        return None
    if 100 * peak >= (100 + target) * reference:
        return True
    return False if row['complete'] else None


def vectors(row, prior, library):
    bars = row['bars']
    if len(bars) != len(prior) + 1 or bars[-1][3] != row['reference_fen']:
        raise ValueError('日 K 与分时序列不匹配')
    today = paths.vectors(row)[1]
    daily = candle_study.daily_vector(row, bars[1:])
    full = []
    for i, day in enumerate(prior):
        frame = library[day][row['code']]
        if (len(frame['prices']) != len(PATH_CLOCKS) + 2 or len(frame['prices']) != len(frame['volumes'])
                or frame['prices'][-1] != bars[i + 1][3]):
            raise ValueError('历史分时不完整或与日 K 收盘价不符')
        previous = dict(frame, reference_fen=bars[i][3], typical_shares=row['typical_shares'])
        full.extend(paths.vectors(previous)[1])
    scale = sqrt(len(prior))
    joint = (*today, *daily, *(v / scale for v in full))
    return today, (*today, *daily), joint


def forecast(row, history, labels, mode, vector):
    # One common group: a high D-day gain is not required for a high D+1 outcome.
    query = dict(band='all', code=row['code'])
    neighbors = paths.nearest_examples(query, history, mode, vector=vector)
    if len(neighbors) != paths.NEIGHBORS:
        return None
    hits = [labels[e.date, e.code] for _, e in neighbors]
    if None in hits or any(e.net is None for _, e in neighbors):
        return None
    return dict(code=row['code'], price_fen=row['price_fen'], gain=row['gain'], hits=sum(hits),
                net=fmean(e.net for _, e in neighbors), distance=fmean(d for d, _ in neighbors),
                matches=[dict(date=e.date, code=e.code, distance=d, net=e.net, hit=labels[e.date, e.code])
                         for d, e in neighbors])


def rank(scores):
    passed = [p for p in scores if p['hits'] * 2 >= paths.NEIGHBORS and p['net'] > 0]
    passed.sort(key=lambda p: (-p['hits'], -p['net'], p['distance'], p['code']))
    return passed


def select(sample, features, history, labels):
    frozen, counts, passed = {}, {}, {}
    for mode, name in enumerate(MODELS):
        scores = []
        for row in sample['records']:
            score = forecast(row, history, labels, mode, features[row['code']][mode])
            if score is not None:
                scores.append(score)
        ordered = rank(scores)
        frozen[name] = ordered[:1]
        passed[name] = [p['code'] for p in ordered]
        counts[name] = dict(scored=len(scores), passed=len(ordered))
    return dict(date=sample['date'], due=sample['due'], inputs=sample['inputs'], daily=sample['daily'],
                complete=len(features), counts=counts, passed=passed, frozen=frozen)


def walk(samples, library, target, budget):
    history = deque(maxlen=paths.WINDOW)
    signals, labels = [], {}
    prior_due = None
    for sample in samples:
        day = sample['date']
        if not day < sample['due'] or (prior_due and prior_due != day):
            raise ValueError('次日标签尚未就绪或日期不连续')
        prior_due = sample['due']
        started = perf_counter()
        features = {r['code']: vectors(r, sample['prior'], library) for r in sample['records']}
        if len(features) != len(sample['records']):
            raise ValueError('同日重复股票')
        if len(history) == paths.WINDOW:
            signal = select(sample, features, history, labels)
            signal['seconds'] = perf_counter() - started
            signals.append(signal)
        # The outcome of this signal first enters a vote on its due date.
        examples = []
        for row in sample['records']:
            code = row['code']
            labels[day, code] = outcome(row, target)
            examples.append(paths.Example(day, code, features[code], paths.slot_return(row, budget)))
        history.append(dict(all=examples))
    return signals, labels


def funnel(signals, labels, samples, name):
    counts = Counter(s['counts'][name]['passed'] for s in signals)
    chosen = [labels[s['date'], r['code']] for s in signals for r in s['frozen'][name]]
    passed = [labels[s['date'], code] for s in signals for code in s['passed'][name]]
    eligible = [labels[s['date'], r['code']] for s in samples for r in s['records']]
    return dict(days=len(signals), zero=counts[0], one=counts[1], multiple=len(signals) - counts[0] - counts[1],
                maximum=max(counts), eligible=len(eligible), scored=sum(s['counts'][name]['scored'] for s in signals),
                passed=len(passed), chosen=len(chosen), submitted=sum(len(s['picks'][name]) for s in signals),
                eligible_hit=mean_known(eligible), passed_hit=mean_known(passed), chosen_hit=mean_known(chosen))


def simulate(engine, pool, signals, samples, days, settings):
    names = {r['code'] for signal in signals for items in signal['frozen'].values() for r in items}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        timeline, prices, _, _ = candles.daily_window(conn, days, names)
    cases = scenarios(settings)
    accounts = {f'{model}_0955_{case}': AuctionAccount(cases[case], '0955')
                for model in MODELS for case in ('base', 'slip')}
    coverage = []
    for i, day in enumerate(days):
        held = set().union(*(a.holdings for a in accounts.values()))
        frozen = signals[i]['frozen'] if i < len(signals) else {}
        codes = {p['code'] for picks in frozen.values() for p in picks}
        yesterday = timeline[candles.WINDOW + i - 1]
        previous = {c: prices[yesterday, c][3] for c in codes | held if (yesterday, c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, held, settings, subset=codes | held, previous=previous)
        coverage.append(market.coverage)
        if i:
            risk.settle(market, accounts)
        if not frozen:
            break
        for row in samples[i]['records']:
            if row['code'] in codes:
                strength.verify_signal(market, row)
        picks, checks = candles.submission(market, frozen, settings)
        signals[i].update(picks=picks, checks=checks)
        for key, account in accounts.items():
            account.enter(market, picks[key.split('_')[0]], days[i + 1])
    return {k: v.report() for k, v in accounts.items()}, coverage


def study(engine, pool, report, *, target=3):
    if report.get('primary') != history_paths.PRIMARY or not 1 <= target <= 30:
        raise ValueError('需要 history_paths 报告，目标涨幅为 1 至 30 个百分点')
    settings = paired.report_settings(report)
    samples = report['samples']
    if len(samples) <= paths.WINDOW or not 1 <= report['lookback'] < candles.WINDOW:
        raise ValueError('学习天数或回看窗口无效')
    start, end = (date.fromisoformat(s['date']) for s in (samples[0], samples[-1]))
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, start, end, False)
        before = sessions(conn, start, report['lookback'])
    timeline = [str(d) for d in list(reversed(before)) + days]
    n = report['lookback']
    for i, (sample, day) in enumerate(zip(samples, days[:-1], strict=True)):
        if (len(before) != n or sample['date'] != str(day) or sample['due'] != str(days[i + 1])
                or sample['prior'] != timeline[i:i + n]):
            raise ValueError('历史窗口、信号或结算日与实际交易日不符')
    split = report.get('split')
    if split and not samples[paths.WINDOW]['date'] < split <= samples[-1]['date']:
        raise ValueError('分段日期必须在预测区间内')
    signals, labels = walk(samples, report['library'], target, settings.capital * 100 // settings.count)
    print(f'完成 {len(signals)} 日历史匹配，开始核对收盘委托和次日卖出', file=sys.stderr, flush=True)
    selected = samples[paths.WINDOW:]
    accounts, coverage = simulate(engine, pool, signals, selected, days[paths.WINDOW:], settings)
    stats = {}
    for key, account in accounts.items():
        part = transfer.summary(account, signals, settings.capital * 100, split)
        part['full'].update(cohorts.concentration(account, signals, settings.capital))
        stats[key] = part
    counts = {k: funnel(signals, labels, selected, k) for k in MODELS}
    return dict(primary=PRIMARY, target=target, lookback=n, settings=report['settings'], split=split,
                signals=signals, coverage=coverage, accounts=accounts, stats=stats, funnel=counts,
                summary=stats[PRIMARY]['full'])


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--target', type=int, default=3, help='次日开盘十分钟触及涨幅，单位为百分点')
    paired.run(study, __doc__, 'history_paths', options=options)
