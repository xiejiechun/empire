"""Walk-forward local shape signals followed by read-only five-level execution replay."""
import sys
from collections import Counter, deque
from dataclasses import replace
from datetime import date
from statistics import fmean
from time import perf_counter

from sqlalchemy import bindparam, text

from . import (
    candles,
    cohorts,
    local_shapes,
    multiday,
    paired,
    paths,
    risk,
    strength,
    validation,
)
from .auction import AuctionAccount, scenarios
from .path_outcomes import mean_known
from .portfolio import clock
from .replay import MORNING_END, OPEN, calendar, load_market

MODELS = ('gain', *local_shapes.COMBOS, 'rolling')
PRIMARY = 'rolling_0955_base'


def activation(history, budget):
    rows = [r for s in history for r in s['records']]
    baseline = mean_known(multiday.outcome(r, 3) for r in rows)['mean']
    result = {}
    for key in local_shapes.COMBOS:
        valid = [(s['date'], r) for s in history for r in s['records']
                 if r['shape']['flags'][key] and multiday.outcome(r, 3) is not None
                 and paths.slot_return(r, budget) is not None]
        rate = fmean(multiday.outcome(r, 3) for _, r in valid) if valid else None
        net = fmean(paths.slot_return(r, budget) for _, r in valid) if valid else None
        active = len(valid) >= 20 and len({d for d, _ in valid}) >= 5 and net > 0 and rate >= baseline + .03
        result[key] = dict(active=active, n=len(valid), days=len({d for d, _ in valid}), rate=rate,
                           net=net, baseline=baseline)
    return result


def walk(samples, budget):
    history = deque(maxlen=20)
    signals = []
    previous = None
    for sample in samples:
        if not sample['date'] < sample['due'] or previous and previous != sample['date']:
            raise ValueError('标签必须已在当前信号日前揭晓且日期连续')
        previous = sample['due']
        if len(history) == 20:
            started = perf_counter()
            enabled = activation(history, budget)
            passed = {key: [] for key in MODELS}
            scores = {}
            for row in sample['records']:
                if row['price_fen'] >= row['upper_fen']:
                    raise ValueError('14:50涨停不能入选')
                passed['gain'].append(row)
                flags = row['shape']['flags']
                for key in local_shapes.COMBOS:
                    if flags[key]:
                        passed[key].append(row)
                supported = [v['net'] for k, v in enabled.items() if v['active'] and flags[k]]
                if supported:
                    passed['rolling'].append(row)
                    scores[row['code']] = max(supported)
            frozen = {}
            for key, rows in passed.items():
                rows.sort(key=lambda r: (-scores[r['code']], r['code']) if key == 'rolling'
                          else (-r['gain'], r['code']))
                frozen[key] = [{k: r[k] for k in ('code', 'price_fen', 'gain')} for r in rows[:1]]
            signals.append(dict(date=sample['date'], due=sample['due'], complete=len(sample['records']),
                                enabled=enabled, training_start=history[0]['date'],
                                training_end=history[-1]['date'], training_due=history[-1]['due'],
                                passed={k: [r['code'] for r in rows] for k, rows in passed.items()},
                                frozen=frozen, seconds=perf_counter() - started))
        history.append(sample)
    return signals


def accounts_for(settings):
    cases = scenarios(settings)
    result = {}
    for model in MODELS:
        for policy, case in (('0955', 'base'), ('0955', 'slip'), ('confirmed', 'base')):
            result[f'{model}_{policy}_{case}'] = AuctionAccount(cases[case], policy)
        result[f'{model}_confirmed_slow'] = AuctionAccount(replace(settings, reaction=60), 'confirmed')
    return result


def observe(market, codes):
    result = {}
    for code in sorted(codes):
        tape = market.tapes.get(code)
        reference = market.reference(code)
        hit = next((q for q in tape.exits if OPEN <= q.second < MORNING_END
                    and q.price * 100 >= 103 * reference), None) if tape and reference else None
        result[code] = dict(peak_fen=tape.peak if tape else None,
                            peak_time=clock(tape.peak_second) if tape and tape.peak_second is not None else None,
                            first_hit_time=clock(hit.second) if hit else None,
                            complete=bool(tape and tape.morning_complete))
    return result


def replay(engine, pool, report, signals, settings):
    names = {r['code'] for s in signals for items in s['frozen'].values() for r in items}
    samples = report['samples'][20:]
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, date.fromisoformat(signals[0]['date']), date.fromisoformat(signals[-1]['date']), False)
        timeline, prices, _, _ = candles.daily_window(conn, days, names)
    accounts = accounts_for(settings)
    coverage = []
    for i, day in enumerate(days):
        held = set().union(*(a.holdings for a in accounts.values()))
        signal = signals[i] if i < len(signals) else None
        codes = {r['code'] for items in signal['frozen'].values() for r in items} if signal else set()
        prior_codes = {r['code'] for items in signals[i - 1]['frozen'].values() for r in items} if i else set()
        requested = held | codes | prior_codes
        prior = timeline[candles.WINDOW + i - 1]
        previous = {c: prices[prior, c][3] for c in requested if (prior, c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            query = text('SELECT unified_code,content_hash FROM yuanhang_level1_day '
                         'WHERE trade_date=:day AND unified_code IN :codes')
            query = query.bindparams(bindparam('codes', expanding=True))
            versions = dict(conn.execute(query, dict(day=day, codes=sorted(requested))).all())
            expected = report['audit']['replay_hashes'][str(day)]
            for code in requested & expected.keys():
                if code not in versions or versions[code].hex() != expected[code]:
                    raise ValueError(f'{day} {code}回放版本变化')
            market = load_market(conn, pool, day, held | prior_codes, settings, subset=requested, previous=previous)
        coverage.append(market.coverage)
        if i:
            yesterday_codes = {r['code'] for items in signals[i - 1]['frozen'].values() for r in items}
            signals[i - 1]['next_observations'] = observe(market, yesterday_codes)
            risk.settle(market, accounts)
        if signal:
            if signal['date'] != str(day) or signal['due'] != str(days[i + 1]):
                raise ValueError('模拟账户与信号日期不符')
            for row in samples[i]['records']:
                if row['code'] in codes:
                    strength.verify_signal(market, row)
            picks, checks = candles.submission(market, signal['frozen'], settings)
            signal.update(picks=picks, checks=checks)
            for key, account in accounts.items():
                account.enter(market, picks[key.split('_0955')[0].split('_confirmed')[0]], days[i + 1])
        if (i + 1) % 10 == 0 or not signal:
            print(f'{day} 完成{i + 1}/{len(days)}日五档模拟', file=sys.stderr, flush=True)
    return {k: v.report() for k, v in accounts.items()}, coverage


def funnel(signals, samples, key):
    lookup = {(s['date'], r['code']): r for s in samples for r in s['records']}
    counts = Counter(len(s['passed'][key]) for s in signals)
    natural = [lookup[s['date'], c] for s in signals for c in s['passed'][key]]
    chosen = [lookup[s['date'], r['code']] for s in signals for r in s['frozen'][key]]
    return dict(total=len(natural), zero=counts[0], one=counts[1], multiple=len(signals)-counts[0]-counts[1],
                maximum=max(counts, default=0), chosen=len(chosen),
                submitted=sum(len(s['picks'][key]) for s in signals),
                targets={str(n): dict(natural=mean_known(multiday.outcome(r, n) for r in natural),
                                      chosen=mean_known(multiday.outcome(r, n) for r in chosen)) for n in (1, 2, 3, 5)})


def statistics(accounts, signals, settings, split):
    result = {}
    for key, account in accounts.items():
        part = dict(full=validation.segment(account, settings.capital * 100, 0, len(signals)))
        pivot = sum(s['date'] < split for s in signals)
        part.update(early=validation.segment(account, settings.capital * 100, 0, pivot),
                    later=validation.segment(account, settings.capital * 100, pivot, len(signals)))
        part['full'].update(cohorts.concentration(account, signals, settings.capital))
        part['months'] = {}
        for month in sorted({s['date'][:7] for s in signals}):
            ids = [i for i, s in enumerate(signals) if s['date'].startswith(month)]
            part['months'][month] = validation.segment(account, settings.capital * 100, ids[0], ids[-1]+1)
        result[key] = part
    return result


def study(engine, pool, report):
    if report.get('primary') != 'local_factors':
        raise ValueError('请先完成local_factors并保存单因子结果')
    settings = paired.report_settings(report)
    signals = walk(report['samples'], settings.capital * 100 // settings.count)
    accounts, coverage = replay(engine, pool, report, signals, settings)
    stats = statistics(accounts, signals, settings, report['split'])
    return dict(primary=PRIMARY, settings=report['settings'], split=report['split'],
                signals=signals, accounts=accounts, coverage=coverage, stats=stats,
                funnel={k: funnel(signals, report['samples'][20:], k) for k in MODELS},
                summary=stats[PRIMARY]['full'], source_sha256=report['source_sha256'], audit=report['audit'])


if __name__ == '__main__':
    paired.run(study, __doc__, 'local_factors')
