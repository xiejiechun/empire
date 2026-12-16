"""Read-only preparation and first-stage factor analysis for local shape research."""
import argparse
import json
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from pathlib import Path
from random import Random
from statistics import fmean

from sqlalchemy import bindparam, text

from empire.core.config import load_config
from empire.plugins.infra.mysql_store import make_engine

from . import candle_study, candles, history_paths, local_shapes, multiday, paths
from .path_outcomes import mean_known
from .replay import board, calendar


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def write(path, report):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(report, stream, ensure_ascii=False, allow_nan=False, indent=2, default=str)
        stream.write('\n')


def describe(rows, budget):
    targets = {str(n): mean_known(multiday.outcome(r, n) for r in rows) for n in (1, 2, 3, 5)}
    return dict(n=len(rows), targets=targets,
                open_gap=mean_known(r['first_fen'] / r['next_reference_fen'] - 1
                                    if r['first_fen'] and r['next_reference_fen'] else None for r in rows),
                high_open=mean_known(r['first_fen'] > r['next_reference_fen']
                                     if r['first_fen'] and r['next_reference_fen'] else None for r in rows),
                slot=mean_known(paths.slot_return(r, budget) for r in rows),
                status=dict(Counter(r['status'] for r in rows)),
                morning=candle_study.describe(rows))


def matched(samples, factor, budget):
    by_day = {}
    for sample in samples:
        groups = defaultdict(lambda: ([], []))
        for row in sample['records']:
            flag = row['shape']['flags'][factor]
            if flag is not None:
                groups[row['band'], row['code'][-2:], board(row['code'])][bool(flag)].append(row)
        deltas = []
        for no, yes in groups.values():
            if not no or not yes:
                continue
            # Unknown outcomes are retained in group counts but cannot supply a pair estimate.
            hit = [mean_known(multiday.outcome(r, 3) for r in side) for side in (no, yes)]
            net = [mean_known(paths.slot_return(r, budget) for r in side) for side in (no, yes)]
            if all(v['known'] for v in (*hit, *net)):
                deltas.append((hit[1]['mean'] - hit[0]['mean'], net[1]['mean'] - net[0]['mean']))
        if deltas:
            by_day[sample['date']] = [fmean(v[i] for v in deltas) for i in (0, 1)]
    values = list(by_day.values())
    result = dict(days=len(values), daily=by_day)
    rng = Random(20261214)
    for i, name in enumerate(('hit_delta', 'slot_delta')):
        boot = sorted(fmean(rng.choice(values)[i] for _ in values) for _ in range(1000)) if values else []
        result[name] = dict(mean=fmean(v[i] for v in values) if values else None,
                            ci95=[boot[24], boot[974]] if boot else None)
    return result


def analyze(samples, split, budget):
    result = {}
    for period, subset in dict(full=samples, early=[s for s in samples if s['date'] < split],
                               later=[s for s in samples if s['date'] >= split]).items():
        rows = [r for s in subset for r in s['records']]
        result[period] = dict(baseline=describe(rows, budget), factors={})
        for key in local_shapes.FACTORS:
            result[period]['factors'][key] = dict(
                yes=describe([r for r in rows if r['shape']['flags'][key] is True], budget),
                no=describe([r for r in rows if r['shape']['flags'][key] is False], budget),
                unknown=sum(r['shape']['flags'][key] is None for r in rows), matched=matched(subset, key, budget))
    return result


def prepare(engine, history, original):
    if history['primary'] != history_paths.PRIMARY or history['report_sha256'] != original['_sha256']:
        raise ValueError('history_paths 与原始路径来源不符')
    samples = history['samples']
    names = {r['code'] for s in original['samples'] for r in s['records']}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, date.fromisoformat(samples[0]['date']), date.fromisoformat(samples[-1]['date']), False)
        timeline, prices, actions, fingerprint = candles.daily_window(conn, days, names)
        newer = list(conn.execute(text('SELECT trade_date,COUNT(*) FROM yuanhang_level1_day '
                                       'WHERE trade_date>=:last GROUP BY trade_date ORDER BY trade_date DESC LIMIT 5'),
                                  dict(last=days[-1])).tuples())
    if fingerprint != history['daily_sha256']:
        raise ValueError('日K或权息版本变化，须重跑历史报告')
    candles.enrich(original['samples'], timeline, prices, actions)
    for i, (sample, old) in enumerate(zip(samples, original['samples'], strict=True)):
        if (sample['date'] != str(days[i]) or sample['due'] != str(days[i + 1])
                or old['date'] != sample['date'] or sample['prior'] != [str(d) for d in timeline[i + 15:i + 20]]):
            raise ValueError('历史窗口或信号/结算日期不符')
        lookup = {r['code']: r for r in old['records']}
        if len({r['code'] for r in sample['records']}) != len(sample['records']):
            raise ValueError('重复股票')
        for row in sample['records']:
            source = lookup[row['code']]
            if source['daily'] is None or source['prices'] != row['prices'] or source['volumes'] != row['volumes']:
                raise ValueError('信号路径或日K资格变化')
            bars = source['daily']['bars']
            if bars[-6:] != row['bars'] or row['price_fen'] >= row['upper_fen']:
                raise ValueError('日K对齐或涨停排除失效')
            row['shape'] = local_shapes.features(row, sample['prior'], history['library'], bars)
    # History reports hash a requested subset, not the entire market. Reconstruct
    # that exact request before trusting any saved outcome or reading new fills.
    current = {s['date']: {r['code'] for r in s['records']} for s in samples}
    previous = {s['due']: {r['code'] for r in s['records']} for s in samples}
    hashes = {}
    query = text('SELECT unified_code,content_hash FROM yuanhang_level1_day '
                 'WHERE trade_date=:day AND unified_code IN :codes ORDER BY unified_code')
    query = query.bindparams(bindparam('codes', expanding=True))
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        for coverage in history['coverage']:
            day = coverage['date']
            codes = set(history['library'].get(day, {})) | current.get(day, set()) | previous.get(day, set())
            rows = list(conn.execute(query, dict(day=day, codes=sorted(codes))).tuples())
            signature = sha256()
            for code, value in rows:
                signature.update(code.encode('ascii') + value)
            if len(rows) != coverage['replay'] or signature.hexdigest() != coverage['replay_sha256']:
                raise ValueError(f'{day}历史请求集合或回放版本变化')
            hashes[day] = {code: value.hex() for code, value in rows}
    return dict(replay_hashes=hashes, daily_sha256=fingerprint, latest_replay=[dict(date=str(d), securities=n) for d, n in newer],
                signal_days=len(samples), predictions=len(samples) - 20,
                repeated_dates=True, other_pools_comparable=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', type=Path)
    parser.add_argument('paths', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('输出已存在')
    original = json.loads(args.paths.read_text(encoding='utf8'))
    original['_sha256'] = digest(args.paths)
    history = json.loads(args.history.read_text(encoding='utf8'))
    engine = make_engine(load_config()['mysql'], pool_size=1)
    try:
        audit = prepare(engine, history, original)
    finally:
        engine.dispose()
    result = dict(primary='local_factors', settings=history['settings'], split=history['split'],
                  audit=audit, samples=history['samples'], coverage=history['coverage'],
                  source_sha256=dict(history=digest(args.history), paths=digest(args.paths),
                                     hypotheses=digest('docs/overnight-local-shapes.md')))
    budget = history['settings']['capital'] * 100 // history['settings']['count']
    result['analysis'] = analyze(history['samples'][20:], result['split'], budget)
    write(args.output, result)
    print(json.dumps({k: v for k, v in audit.items() if k != 'replay_hashes'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
