"""取每个合格股票信号日前连续 N 日完整分时，重读信号和次日行情。"""
import argparse
import sys
from collections import Counter, defaultdict
from datetime import date

from . import candles, continuation, gaps, paired, path_outcomes, paths, strength
from .replay import CLOSE, SIGNAL, calendar, cents, load_market

PRIMARY = 'multiday_paths'


def full_session(tape, bar, freshness):
    if not tape or not tape.path or not tape.at_1455 or not tape.close:
        return None
    penultimate, close = tape.at_1455, tape.close
    if not (0 <= SIGNAL + 300 - penultimate.second <= 60 and 0 <= close.second - CLOSE <= freshness):
        return None
    if close.price != cents(bar[3]) or penultimate.price <= 0:
        return None
    shares = (*tape.path_volume, penultimate.volume, close.volume)
    if not shares[0] or any(x > y for x, y in zip(shares, shares[1:])):
        return None
    return dict(prices=(*tape.path, penultimate.price, close.price), volumes=shares,
                missing_opening=tape.missing_auction)


def plan(samples, timeline, lookback):
    required = defaultdict(set)
    for i, sample in enumerate(samples):
        cut = i + candles.WINDOW
        prior = timeline[cut - lookback:cut]
        if not prior[-1] < timeline[cut] or str(timeline[cut]) != sample['date']:
            raise ValueError('历史分时必须早于信号日')
        sample['prior'] = prior
        codes = [r['code'] for r in sample['records'] if r['daily']]
        if len(codes) != len(set(codes)):
            raise ValueError('信号日股票重复')
        for day in prior:
            required[day].update(codes)
    return required


def prepare(sample, market, library, settings, rejected):
    rows = [r for r in sample['records'] if r['daily']]
    profiles = {r['code']: dict(typical_shares=r['typical_shares']) for r in rows}
    _, eligible = gaps.eligible_rows(market, set(profiles), profiles, settings)
    result = []
    for row in rows:
        code = row['code']
        strength.verify_signal(market, row)
        if code not in eligible:
            raise ValueError(f'{market.day} {code} 信号资格已变动，请重跑 --paths')
        if any(code not in library[d] for d in sample['prior']):
            rejected['missing_path'] += 1
            continue
        item = paths.sample(market, eligible[code])
        item['bars'] = row['daily']['bars'][-len(sample['prior']) - 1:]
        result.append(item)
    return dict(date=market.day, due=sample['due'], prior=sample['prior'], records=result,
                inputs=len(sample['records']), daily=len(rows))


def study(engine, pool, report, *, lookback=5):
    if report.get('primary') != continuation.PRIMARY or report.get('select_only') or not report['samples']:
        raise ValueError('请提供 --paths 的完整日内报告')
    if not 1 <= lookback < candles.WINDOW:
        raise ValueError('历史完整分时天数须为 1 至 19')
    settings = paired.report_settings(report)
    if not settings.auction or settings.count != 5:
        raise ValueError('需要竞价设置及五个等额预算名额')
    samples = report['samples']
    dates = [date.fromisoformat(s['date']) for s in samples]
    codes = {r['code'] for s in samples for r in s['records']}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, dates[0], dates[-1], False)
        if dates != days[:-1] or any(s['due'] != str(d) for s, d in zip(samples, days[1:], strict=True)):
            raise ValueError('路径与交易日历不一致')
        timeline, prices, actions, digest = candles.daily_window(conn, days, codes)
    daily_counts = candles.enrich(samples, timeline, prices, actions)
    required = plan(samples, timeline, lookback)
    library, coverage, prepared = {}, [], []
    probes, previous_rows, rejected = {}, [], Counter()
    for j in range(candles.WINDOW - lookback, len(timeline)):
        day, i = timeline[j], j - candles.WINDOW
        held = set(probes)
        current = samples[i] if 0 <= i < len(samples) else None
        requested = required[day] | held
        if current:
            requested.update(r['code'] for r in current['records'] if r['daily'])
        previous = {c: prices[timeline[j - 1], c][3] for c in requested if (timeline[j - 1], c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, held, settings, subset=requested, previous=previous,
                                 observe_only=i < 0)
        coverage.append(market.coverage)
        if probes:
            continuation.settle_samples(market, probes, previous_rows)
            for row in previous_rows:
                tape = market.tapes.get(row['code'])
                row.update(peak_fen=tape.peak if tape else None, complete=bool(tape and tape.morning_complete))
        if current:
            ready = prepare(current, market, library, settings, rejected)
            prepared.append(ready)
            previous_rows = ready['records']
            probes = path_outcomes.orders(market, previous_rows, settings, days[i + 1])
        # Only later signal days can access this session's 14:55 and closing print.
        library[day] = {}
        for code in sorted(required[day]):
            frame = full_session(market.tapes.get(code), prices[day, code], settings.freshness)
            if frame:
                library[day][code] = frame
        if (i + 1) % 10 == 0:
            print(f'{day} 已复核 {i + 1} 个信号日', file=sys.stderr, flush=True)
    summary = dict(days=len(samples), daily=daily_counts, rejected=dict(rejected),
                   observations=sum(len(s['records']) for s in prepared),
                   requested=sum(map(len, required.values())), complete=sum(map(len, library.values())))
    return dict(primary=PRIMARY, settings=report['settings'], split=report.get('split'), lookback=lookback,
                coverage=coverage, samples=prepared, daily_sha256=digest, summary=summary,
                library={str(day): frames for day, frames in library.items() if frames})


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--lookback', type=int, default=5, help='信号日前完整交易日个数')
    paired.run(study, __doc__, '--paths', options=options)
