"""核对已有成交额排名，按日提取下一组 240 只股票的 14:50 路径。"""
import argparse
import json
import sys
from datetime import date
from hashlib import sha256
from pathlib import Path
from statistics import median

from . import cohorts, gaps, paired, paths, risk, transfer
from .replay import load_market

PRIMARY = 'turnover_361_600'
NEXT = 'turnover_601_840'
OFFSET = 3 * gaps.POOL_SIZE
STOP = 5 * gaps.POOL_SIZE


def validate(report):
    for sample, coverage in zip(report['samples'], report['coverage'], strict=True):
        codes = set(sample['pool'])
        if len(codes) != STOP - OFFSET or len(codes) != len(sample['pool']):
            raise ValueError('扩展预选池缺少股票或重复')
        if coverage['date'] != sample['date'] or not sample['history_end'] < sample['date']:
            raise ValueError('扩展池日期或日线截止日不一致')
        for row in sample['records']:
            if row['code'] not in codes or row['price_fen'] * 100 < row['reference_fen'] * 107:
                raise ValueError('候选不在扩展池中或涨幅不足 7%')


def universe(history, day, second, third, previous_pool=None):
    start = OFFSET if previous_pool is None else STOP
    stop = start + STOP - OFFSET
    pools, profiles = history.shortlist(day, count=stop)
    ordered = pools['turnover']
    previous = (second['primary_pool'], second['pool'], third['pool'])
    if len(ordered) != stop or len(set(ordered)) != stop:
        raise ValueError(f'{day} 成交额预选不足或重复')
    for i, codes in enumerate(previous):
        if set(ordered[i * gaps.POOL_SIZE:(i + 1) * gaps.POOL_SIZE]) != set(codes):
            raise ValueError(f'{day} 第 {i + 1} 组与原报告不一致')
    if previous_pool is not None and ordered[OFFSET:STOP] != previous_pool:
        raise ValueError(f'{day} 第 361 至 600 名与原报告不一致')
    return ordered[start:], profiles


def activity(history):
    totals = [sum(row[1] for row in rows.values()) for _, rows in list(history.days)[-6:]]
    return dict(previous_yuan=totals[-1], prior_median_yuan=median(totals[:-1]))


def extract(engine, pool, reference, *, third, after=None):
    raw = third.read_bytes()
    validation = json.loads(raw)
    cohorts.check_inputs(reference, validation)
    options = reference['settings'][transfer.ISOLATED]
    extra = {}
    prior = None
    if after is not None:
        body = after.read_bytes()
        prior = json.loads(body)
        validate(prior)
        if (prior['primary'] != PRIMARY or prior['third_sha256'] != sha256(raw).hexdigest()
                or prior['settings'] != options or prior['split'] != reference['split']
                or len(prior['samples']) != len(reference['signals'])):
            raise ValueError('需要同源、同设置的第 361 至 600 名报告')
        extra['after_sha256'] = sha256(body).hexdigest()
        extra['second_sha256'] = prior['report_sha256']
    settings = paired.report_settings(dict(settings=options))
    dates = [date.fromisoformat(s['date']) for s in reference['signals']]
    split = date.fromisoformat(reference['split']) if reference['split'] else None
    _, days, previous, history = risk.calendar_and_history(engine, dates[0], dates[-1], False, split)
    if dates != days[:-1] or str(days[-1]) != reference['samples'][-1]['due']:
        raise ValueError('信号日或最后结算日已变化')
    samples, coverage = [], []
    for i, day in enumerate(dates):
        left, right = reference['signals'][i], validation['signals'][i]
        if left['history_end'] != str(previous):
            raise ValueError(f'{day} 历史日线截止日不一致')
        previous_pool = None
        if prior:
            old = prior['samples'][i]
            if (old['date'], old['due'], old['history_end']) != (str(day), str(days[i + 1]), str(previous)):
                raise ValueError(f'{day} 扩展池日期不一致')
            previous_pool = old['pool']
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            history.advance(previous, gaps.daily_bars(conn, previous))
            codes, profiles = universe(history, day, left, right, previous_pool)
            market = load_market(conn, pool, day, set(), settings, subset=set(codes), previous=history.previous)
        info, eligible = gaps.eligible_rows(market, set(codes), profiles, settings)
        records = [paths.sample(market, row) for row in eligible.values()
                   if row['price_fen'] * 100 >= market.reference(row['code']) * 107]
        samples.append(dict(date=day, due=days[i + 1], history_end=previous, pool=codes, records=records))
        if prior:
            samples[-1]['activity'] = activity(history)
        coverage.append(dict(**market.coverage, selection=info))
        previous = day
        if (i + 1) % 5 == 0 or i + 1 == len(dates):
            print(f'{day} 路径检查完成 {i + 1}/{len(dates)} 日', file=sys.stderr, flush=True)
    summary = dict(days=len(samples), count=sum(len(s['records']) for s in samples))
    return dict(primary=NEXT if prior else PRIMARY, samples=samples, coverage=coverage, summary=summary,
                settings=options, split=split, third_sha256=sha256(raw).hexdigest(), **extra)


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--third', type=Path, required=True, help='第 241 至 360 名的 transfer 报告')
    options.add_argument('--after', type=Path, help='核对第 361 至 600 名后继续提取第 601 至 840 名')
    paired.run(extract, __doc__, '第 121 至 240 名的 transfer', options=options)
