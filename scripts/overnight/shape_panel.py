"""只读重放逐股信号、竞价否决及次日五档，生成跨池研究样本。"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from statistics import median

from sqlalchemy import bindparam, text

from . import (
    candles,
    continuation,
    gaps,
    history_paths,
    local_factors,
    local_shapes,
    local_study,
    multiday,
    paired,
    path_outcomes,
    paths,
    patterns,
    strength,
)
from .replay import calendar, cents, load_market

POOLS = ('reference', 'transfer')
PLAN = Path('docs/overnight-shape-transfer.md')


def historical_requests(ranks, timeline):
    # Read each earlier tape once. Membership today always comes from today's ranks alone.
    required = defaultdict(set)
    for i, rank in enumerate(ranks):
        if (rank['date'] != str(timeline[i + 20]) or rank['due'] != str(timeline[i + 21])
                or rank['as_of'] != str(timeline[i + 19]) or len(set(rank['codes'])) != 360
                or len(rank['codes']) != 360):
            raise ValueError('预选池与信号日历不匹配')
        for day in timeline[i + 15:i + 20]:
            required[day].update(rank['codes'][120:])
    return required


def shape(row, prior, library, bars):
    result = local_shapes.features(row, prior, library, bars)

    def afternoon(frame):
        prices, volume = frame['prices'], frame['volumes']
        return prices[45] / prices[24] - 1, volume[45] - volume[24]

    changes, sizes = zip(*(afternoon(library[d][row['code']]) for d in prior), strict=True)
    change, size = afternoon(row)
    result['values'].update(pm_return=change, pm_shares=size, pm_return5=median(changes),
                            pm_shares5=median(sizes))
    result['flags']['pm_strength'] = change > max(0, median(changes)) and size > median(sizes)
    return result


def select(market, rank, prior, prices, actions, library, settings, old):
    codes = rank['codes']
    profiles = {code: dict(typical_shares=rank['typical'][code]) for code in codes}
    groups = {}
    for pool, universe in zip(POOLS, (codes[:120], codes[120:]), strict=True):
        info, eligible = gaps.eligible_rows(market, set(universe), profiles, settings)
        rows, excluded = [], Counter()
        if pool == 'reference' and len(eligible) != old['inputs']:
            raise ValueError(f'{market.day} 前120名基础资格数量变化')
        for code, item in eligible.items():
            row = paths.sample(market, item)
            daily, reason = candles.features(row, market.day, prior, prices, actions)
            if not daily:
                excluded[reason] += 1
                continue
            dates = [str(d) for d in prior[-5:]]
            if any(code not in library[d] for d in dates):
                excluded['missing_history'] += 1
                continue
            row['shape'] = shape(row, dates, library, daily['bars'])
            rows.append(row)
        info.update(daily_excluded=dict(excluded), inputs=len(eligible))
        groups[pool] = dict(date=rank['date'], due=rank['due'], records=rows, selection=info)
    ref = {r['code']: r for r in groups['reference']['records']}
    if set(ref) != {r['code'] for r in old['records']}:
        raise ValueError(f'{market.day} 前120名可比集合变化')
    for saved in old['records']:
        strength.verify_signal(market, saved)
        flags = ref[saved['code']]['shape']['flags']
        if any(flags[k] != v for k, v in saved['shape']['flags'].items()):
            raise ValueError('原池局部形态复算不匹配')
    return groups


def submit(market, rows, settings, due):
    frozen = {r['code']: [r] for r in rows}
    accepted, checks = candles.submission(market, frozen, settings)
    for row in rows:
        row['check'] = checks[row['code']]
    return path_outcomes.orders(market, [r for r in rows if accepted[r['code']]], settings, due)


def settle(market, rows, probes, opening, settings):
    continuation.settle_samples(market, probes, [r for r in rows if r['code'] in probes])
    observations = local_study.observe(market, {r['code'] for r in rows})
    for row in rows:
        code = row['code']
        tape = market.tapes.get(code)
        if code not in probes:
            label = patterns.outcome(market, code, 'reference')
            row.update(**path_outcomes.morning(tape, settings.freshness), next_reference_fen=label['base_fen'],
                       hit=label['hit'], status='veto', remaining=0, net_fen=None, value_fen=None)
        row.update(**observations[code], open_fen=opening.get(code), missing_replay=tape is None,
                   halted_open=market.halted(code, 9 * 3600 + 1800))
        if row['hit'] != multiday.outcome(row, 3) or bool(row['first_hit_time']) != (row['hit'] is True):
            raise ValueError(f'{market.day} {code} 冲高标签或时间不一致')


def load_day(conn, pool, day, held, requested, previous, settings, observe):
    params = dict(day=day, codes=sorted(requested))
    versions = text('SELECT unified_code,content_hash FROM yuanhang_level1_day '
                    'WHERE trade_date=:day AND unified_code IN :codes')
    hashes = {c: v.hex() for c, v in conn.execute(versions.bindparams(bindparam('codes', expanding=True)), params)}
    sql = text('SELECT unified_code,open FROM yuanhang_daily_price WHERE trade_date=:day '
               'AND unified_code IN :codes AND volume_shares>0 AND open>0')
    opening = {c: cents(v) for c, v in conn.execute(sql.bindparams(bindparam('codes', expanding=True)),
                                                   dict(day=day, codes=sorted(held)))}
    market = load_market(conn, pool, day, held, settings, subset=requested, previous=previous,
                         observe_only=observe)
    return market, hashes, opening


def prepare(engine, pool, report, *, history, original):
    if (report['primary'] != 'shape_universe' or local_factors.digest(history) != report['report_sha256']
            or report['prior_input'] != report['report_sha256']
            or local_factors.digest(original) != report['sources']['original']):
        raise ValueError('需要与预选报告和多日回测同源的分时输入')
    old = json.loads(history.read_bytes())
    source = json.loads(original.read_bytes())
    source['_sha256'] = report['sources']['original']
    audit = local_factors.prepare(engine, old, source)
    original_hashes = audit.pop('replay_hashes')
    del source
    settings = paired.report_settings(report)
    ranks = report['ranks']
    names = {c for rank in ranks for c in rank['codes']}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, date.fromisoformat(ranks[0]['date']), date.fromisoformat(ranks[-1]['date']), False)
        timeline, prices, actions, daily_hash = candles.daily_window(conn, days, names)
    required = historical_requests(ranks, timeline)
    groups = {key: [] for key in POOLS}
    versions, coverage, probes, rows = {}, [], {}, []
    library = old['library']
    for j in range(15, len(timeline)):
        day, i = timeline[j], j - 20
        rank = ranks[i] if 0 <= i < len(ranks) else None
        held = {r['code'] for r in rows}
        requested = required[day] | held | (set(rank['codes']) if rank else set())
        yesterday = timeline[j - 1]
        previous = {c: prices[yesterday, c][3] for c in requested if (yesterday, c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market, hashes, opening = load_day(conn, pool, day, held, requested, previous, settings, i < 0)
        for c, digest in original_hashes[str(day)].items():
            if c in requested and hashes.get(c) != digest:
                raise ValueError(f'{day} {c} 与原历史回放版本不符')
        versions[str(day)] = hashes
        coverage.append(market.coverage)
        if rows:
            settle(market, rows, probes, opening, settings)
            saved = {r['code']: r for r in old['samples'][i - 1]['records']}
            for r in groups['reference'][-1]['records']:
                expected = saved[r['code']]
                keys = ['hit', 'next_reference_fen', 'peak_fen', 'complete', 'morning_fen', 'morning_shares']
                if r['check']['accepted']:
                    keys.extend(('status', 'net_fen', 'value_fen', 'remaining'))
                if any(r[k] != expected[k] for k in keys):
                    raise ValueError(f"{day} {r['code']} 原池次日配对结果变化")
        if rank:
            samples = select(market, rank, timeline[i:j], prices, actions, library, settings, old['samples'][i])
            for key, sample in samples.items():
                groups[key].append(sample)
            rows = [r for sample in samples.values() for r in sample['records']]
            probes = submit(market, rows, settings, days[i + 1])
        # Only subsequent dates may use the closing print and today's complete path.
        cache = library.setdefault(str(day), {})
        for code in required[day]:
            if (day, code) in prices:
                frame = history_paths.full_session(market.tapes.get(code), prices[day, code], settings.freshness)
                if frame:
                    cache[code] = frame
        if (i + 1) % 5 == 0 or i == len(ranks):
            print(f'{day} replay {i + 1}/{len(days)}', file=sys.stderr, flush=True)
    audit.update(replay_hashes=versions, combined_daily_sha256=daily_hash, other_pools_comparable=True,
                 hypotheses=local_factors.digest(PLAN))
    return dict(primary='shape_panel', settings=report['settings'], split=report['split'], groups=groups,
                coverage=coverage, audit=audit, old_joint=report['old_joint'],
                summary={p: sum(len(s['records']) for s in ss[20:]) for p, ss in groups.items()})


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--history', type=Path, required=True)
    options.add_argument('--original', type=Path, required=True)
    paired.run(prepare, __doc__, 'shape_universe', options=options)
