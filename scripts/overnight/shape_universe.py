"""按历史日线重建三个成交额组，核对历史路径与同日股票池。"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import cohorts, gaps, local_factors, multiday, paired, risk


def rebuild(engine, pool, report, *, original, prior, second, third):
    raw = {name: local_factors.digest(path) for name, path in
           dict(original=original, prior=prior, second=second, third=third).items()}
    old = json.loads(prior.read_bytes())
    left, right = json.loads(second.read_bytes()), json.loads(third.read_bytes())
    cohorts.check_inputs(left, right)
    if (left['report_sha256'] != raw['original'] or report['report_sha256'] != raw['original']
            or old['primary'] != multiday.PRIMARY or old['target'] != 3
            or old['settings'] != report['settings'] or old['split'] != report['split']):
        raise ValueError('旧回测的来源、目标或设置不匹配')
    samples = report['samples']
    start, end = (date.fromisoformat(s['date']) for s in (samples[0], samples[-1]))
    split = date.fromisoformat(report['split'])
    _, days, previous, rolling = risk.calendar_and_history(engine, start, end, False, split)
    ranks = []
    for i, (day, sample, a, b) in enumerate(zip(days[:-1], samples, left['signals'], right['signals'], strict=True)):
        if (str(day) != sample['date'] or sample['date'] != a['date'] or a['history_end'] != str(previous)
                or sample['due'] != str(days[i + 1])):
            raise ValueError('预选池和历史路径的信号日或截止日错位')
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            rolling.advance(previous, gaps.daily_bars(conn, previous))
        universe, profiles = rolling.shortlist(day, count=360)
        codes = universe['turnover']
        for start_rank, expected in zip((0, 120, 240), (a['primary_pool'], a['pool'], b['pool']), strict=True):
            if set(codes[start_rank:start_rank + 120]) != set(expected):
                raise ValueError(f'{day} 日线重建的股票池已变化')
        if not {r['code'] for r in sample['records']} <= set(codes[:120]):
            raise ValueError(f'{day} 原始样本不属于前120名')
        ranks.append(dict(date=day, due=days[i + 1], as_of=previous, codes=codes,
                          typical={c: profiles[c]['typical_shares'] for c in codes}))
        previous = day
        if (i + 1) % 10 == 0:
            print(f'{day} 已核对{i + 1}天预选', file=sys.stderr, flush=True)
    return dict(primary='shape_universe', ranks=ranks, settings=report['settings'], split=report['split'],
                prior_input=old['report_sha256'],
                sources=raw, old_joint=old['funnel']['joint'], summary=dict(days=len(ranks), per_day=360))


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    for key in ('prior', 'second', 'third', 'original'):
        options.add_argument('--' + key, type=Path, required=True)
    paired.run(rebuild, __doc__, 'history_paths', options=options)
