"""按已核对的历史排名重建第 361 至 600 名的全涨跌幅早盘回落样本。"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from statistics import median

from . import candles, extension, gaps, history_paths, local_factors, paired, paths, shape_panel
from .replay import calendar

PLAN = Path('docs/overnight-reclaim.md')
POOLS = ('extension', 'transfer', 'reference')


def validate(source, ranks, panel):
    extension.validate(source)
    if (source['primary'] != extension.PRIMARY or source['report_sha256'] != ranks['sources']['second']
            or source['third_sha256'] != ranks['sources']['third']
            or not source['settings'] == ranks['settings'] == panel['settings']
            or not source['split'] == ranks['split'] == panel['split']):
        raise ValueError('历史预选来源或设置不一致')
    for sample, rank in zip(source['samples'], ranks['ranks'], strict=True):
        if (sample['date'] != rank['date'] or sample['due'] != rank['due']
                or sample['history_end'] != rank['as_of'] or set(rank['codes']) & set(sample['pool'])):
            raise ValueError('成交额组重叠或日期不符')


def candidates(market, sample, prior, prices, actions, library, settings):
    codes = set(sample['pool'])
    profiles = {}
    for c in codes:
        volumes = [prices[d, c][4] for d in prior if (d, c) in prices]
        if not volumes:
            raise ValueError(f'{market.day} {c} 没有成交量历史')
        profiles[c] = dict(typical_shares=median(volumes))
    info, eligible = gaps.eligible_rows(market, codes, profiles, settings)
    observed = {c for c, v in eligible.items() if v['price_fen'] * 100 >= market.reference(c) * 107}
    if observed != {r['code'] for r in sample['records']}:
        raise ValueError(f'{market.day} 与原高涨幅路径集合不符')
    rows, rejected = [], Counter()
    days = [str(d) for d in prior[-5:]]
    for c, item in eligible.items():
        row = paths.sample(market, item)
        daily, reason = candles.features(row, market.day, prior, prices, actions)
        if not daily:
            rejected[reason] += 1
            continue
        if any(c not in library[d] for d in days):
            rejected['missing_history'] += 1
            continue
        row['shape'] = shape_panel.shape(row, days, library, daily['bars'])
        if row['shape']['flags']['morning_fade']:
            rows.append(row)
    info.update(inputs=len(eligible), daily_excluded=dict(rejected))
    return dict(date=sample['date'], due=sample['due'], records=rows, selection=info,
                comparable=len(eligible) - sum(rejected.values()))


def reference_samples(samples):
    return [dict(date=s['date'], due=s['due'], selection=s['selection'], comparable=len(s['records']),
                 records=[r for r in s['records'] if r['shape']['flags']['morning_fade']])
            for s in samples]


def study(engine, pool, source, *, ranks, panel):
    archive = json.loads(panel.read_bytes())
    rank_hash = local_factors.digest(ranks)
    if archive['primary'] != 'shape_panel' or archive['report_sha256'] != rank_hash:
        raise ValueError('原始样本来源不一致')
    validate(source, json.loads(ranks.read_bytes()), archive)
    settings = paired.report_settings(source)
    samples = source['samples']
    start, end = (date.fromisoformat(s['date']) for s in (samples[0], samples[-1]))
    names = {c for s in samples for c in s['pool']}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, start, end, False)
        timeline, prices, actions, digest = candles.daily_window(conn, days, names)
    required = defaultdict(set)
    for i, (d, sample) in enumerate(zip(days[:-1], samples, strict=True)):
        if (str(d) != sample['date'] or str(days[i + 1]) != sample['due']
                or str(timeline[i + 19]) != sample['history_end']):
            raise ValueError('交易日历或历史截止日变化')
        # Pre-fetch earlier paths in date order; future membership never enters the signal.
        for earlier in timeline[i + 15:i + 20]:
            required[earlier].update(sample['pool'])
    groups = {k: reference_samples(s) for k, s in archive['groups'].items()}
    groups['extension'] = []
    hashes = archive['audit']['replay_hashes']
    coverage, rows, probes, library = [], [], {}, {}
    for j in range(15, len(timeline)):
        day, i = timeline[j], j - 20
        sample = samples[i] if 0 <= i < len(samples) else None
        held = {r['code'] for r in rows}
        requested = required[day] | held | (set(sample['pool']) if sample else set())
        prior = timeline[j - 1]
        previous = {c: prices[prior, c][3] for c in requested if (prior, c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market, versions, opening = shape_panel.load_day(
                conn, pool, day, held, requested, previous, settings, i < 0)
        old = hashes[str(day)]
        if any(old[c] != versions.get(c) for c in requested & old.keys()):
            raise ValueError(f'{day} 与历史五档版本不匹配')
        old.update(versions)
        coverage.append(market.coverage)
        if rows:
            shape_panel.settle(market, rows, probes, opening, settings)
        if sample:
            result = candidates(market, sample, timeline[i:j], prices, actions, library, settings)
            groups['extension'].append(result)
            rows = result['records']
            probes = shape_panel.submit(market, rows, settings, days[i + 1])
        cache = {}
        for code in required[day]:
            if (day, code) in prices:
                frame = history_paths.full_session(market.tapes.get(code), prices[day, code], settings.freshness)
                if frame:
                    cache[code] = frame
        library[str(day)] = cache
        library.pop(str(timeline[j - 5]), None)
        if (i + 1) % 10 == 0 or i == len(samples):
            print(f'{day} replay {i + 1}/{len(days)}', file=sys.stderr, flush=True)
    return dict(primary='reclaim_panel', groups=groups, settings=source['settings'], split=source['split'],
                coverage=coverage, audit=dict(replay_hashes=hashes, hypotheses=local_factors.digest(PLAN),
                                              ranks=rank_hash, panel=local_factors.digest(panel), daily=digest),
                summary={k: sum(len(s['records']) for s in ss[paths.WINDOW:]) for k, ss in groups.items()})


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--ranks', type=Path, required=True)
    options.add_argument('--panel', type=Path, required=True)
    paired.run(study, __doc__, 'extension', options=options)
