"""历史限价资料不足时，只配对 14:50 的分时与下一交易日的早盘。"""
import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import date
from pathlib import Path

from empire.core.config import load_config
from empire.core.redaction import redact
from empire.plugins.infra.mysql_store import make_engine

from . import gaps, path_outcomes, paths, patterns, risk, signals
from .replay import SIGNAL, Settings, load_market
from .volume import path_features

OBSERVATION = 'morning_observation'


def observe(market, codes, profiles, settings):
    records, missing, ages = [], [], []
    rejected = Counter()
    for code in codes:
        tape = market.tapes.get(code)
        if not tape:
            missing.append(code)
            continue
        row = signals.factors(code, tape.anchors, market, settings, observe_only=True)
        if isinstance(row, str):
            rejected[row] += 1
            continue
        scaled = row['price_fen'] * 100
        ref = market.reference(code)
        if not 103 * ref <= scaled < 109 * ref:
            rejected['outside_gain_range'] += 1
            continue
        if not path_features(market, row):
            rejected['incomplete_path_or_book'] += 1
            continue
        row['typical_shares'] = profiles[code]['typical_shares']
        ages.append(SIGNAL - tape.anchors[-1].second)
        records.append(paths.price_volume(market, row))
    return records, dict(pool=codes, missing=missing, rejected=dict(rejected),
                         oldest_seconds=max(ages, default=None))


def resolve(market, records, settings):
    for row in records:
        code = row['code']
        tape = market.tapes.get(code)
        label = patterns.outcome(market, code, 'reference')
        row.update(**path_outcomes.morning(tape, settings.freshness), next_reference_fen=label['base_fen'],
                   hit=label['hit'], peak=label['peak_return'], missing_replay=tape is None,
                   missing_opening=tape.missing_auction if tape else None)


def study(engine, pool, start, end, *, middle=False):
    settings = Settings(auction=True)
    first, stop = (gaps.POOL_SIZE, 3 * gaps.POOL_SIZE) if middle else (0, gaps.POOL_SIZE)
    _, days, previous, history = risk.calendar_and_history(engine, start, end, False, None)
    samples, coverage, records = [], [], []
    for i, day in enumerate(days):
        watching = {r['code'] for r in records}
        codes = []
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            history.advance(previous, gaps.daily_bars(conn, previous))
            if i < len(days) - 1:
                pools, profiles = history.shortlist(day, count=stop)
                codes = pools['turnover'][first:stop]
                if len(codes) != stop - first:
                    raise ValueError(f'{day} 预选不足 {stop} 只')
            market = load_market(conn, pool, day, watching, settings, subset=watching.union(codes),
                                 previous=history.previous, observe_only=True)
        coverage.append(market.coverage)
        if i:
            resolve(market, records, settings)
        if codes:
            records, info = observe(market, codes, profiles, settings)
            samples.append(dict(date=day, due=days[i + 1], history_end=previous, records=records, **info))
        previous = day
        if (i + 1) % 10 == 0:
            print(f'{day} 完成 {i + 1} 个交易日，累计 {sum(len(s["records"]) for s in samples)} 个样本',
                  file=sys.stderr, flush=True)
    if not any(s['records'] for s in samples):
        raise ValueError('所选日期缺少可观察的分时样本')
    return dict(primary=OBSERVATION, settings=asdict(settings), samples=samples, coverage=coverage,
                rank_start=first + 1, rank_end=stop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    parser.add_argument('--middle', action='store_true', help='观察过去成交额第 121 至 360 名')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('请指定新报告文件')
    config = {}
    try:
        config = load_config(args.config)
        engine = make_engine(config['mysql'], pool_size=1)
        try:
            with ProcessPoolExecutor(max_workers=2) as pool:
                result = study(engine, pool, args.start, args.end, middle=args.middle)
        finally:
            engine.dispose()
        content = json.dumps(result, ensure_ascii=False, default=str, indent=2, allow_nan=False)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('x', encoding='utf8') as stream:
            stream.write(content + '\n')
        print(args.output)
    except Exception as exc:
        raise SystemExit(redact(exc, config)) from None


if __name__ == '__main__':
    main()
