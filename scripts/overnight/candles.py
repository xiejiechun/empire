"""将截至前一交易日的日 K 接入 14:50 涨幅和下一交易日量价样本。"""
import argparse
import json
import sys
from collections import Counter
from datetime import date
from hashlib import sha256
from itertools import batched
from pathlib import Path
from statistics import fmean, median

from sqlalchemy import bindparam, text

from empire.features.market_review.factor_formula import valid_price
from empire.features.market_review.screener import sessions

from . import (
    cohorts,
    continuation,
    extension,
    observe,
    paired,
    path_outcomes,
    paths,
    risk,
    setups,
    strength,
    transfer,
)
from .auction import AuctionAccount, scenarios
from .replay import calendar, cents, load_market

WINDOW = 20
MODELS = ('gain', 'morning', 'bullish', 'trend', 'volume', 'breakout', 'breakvol')
MANUAL = ('first', 'firstvalid', 'firstbreak', 'firstvol')


def daily_window(conn, days, codes):
    before = sessions(conn, days[0], WINDOW)
    if len(before) != WINDOW:
        raise ValueError('缺少信号日前 20 个交易日')
    timeline = list(reversed(before)) + days
    prices, actions = {}, set()
    sql = text('SELECT p.trade_date,p.unified_code,p.open,p.high,p.low,p.close,p.volume_shares '
               'FROM yuanhang_daily_price p WHERE p.unified_code IN :codes '
               f'AND p.trade_date BETWEEN :start AND :end AND p.volume_shares>0 AND {valid_price("p")} '
               'ORDER BY p.unified_code,p.trade_date').bindparams(bindparam('codes', expanding=True))
    events = text('SELECT ex_date,unified_code FROM yuanhang_corporate_action '
                  'WHERE unified_code IN :codes AND ex_date BETWEEN :start AND :end '
                  'ORDER BY unified_code,ex_date').bindparams(bindparam('codes', expanding=True))
    digest = sha256()
    for batch in batched(sorted(codes), 64):
        params = dict(codes=batch, start=timeline[0], end=days[-2])
        for d, code, o, h, low, c, v in conn.execute(sql, params):
            prices[d, code] = o, h, low, c, int(v)
            digest.update(f'{d},{code},{o},{h},{low},{c},{v}\n'.encode())
        for d, code in conn.execute(events, params):
            actions.add((d, code))
            digest.update(f'ex,{d},{code}\n'.encode())
    return timeline, prices, actions, digest.hexdigest()


def features(row, day, prior, prices, actions):
    if len(prior) != WINDOW or not prior[-1] < day or prior != sorted(set(prior)):
        raise ValueError('日 K 只允许按时间先后使用信号日前的 20 根日线')
    code = row['code']
    if (day, code) in actions or any((d, code) in actions for d in prior):
        return None, 'ex_date'
    bars = [prices.get((d, code)) for d in prior]
    if None in bars:
        return None, 'gap'
    _, highs, _, closes, volumes = zip(*bars, strict=True)
    if cents(closes[-1]) != row['reference_fen'] or median(volumes) != row['typical_shares']:
        raise ValueError(f'{day} {code} 前收或近 20 日股数与分时报告不符')
    opening, high, low, close, volume = bars[-1]
    spread = high - low
    ma5, ma20 = sum(closes[-5:]) / 5, sum(closes) / WINDOW
    daily = dict(body=float((close - opening) / opening),
                 upper_wick=float((high - max(close, opening)) / spread) if spread else None,
                 lower_wick=float((min(close, opening) - low) / spread) if spread else None,
                 gain5=float(close / closes[-6] - 1), ma5=float(ma5), ma20=float(ma20),
                 high20=cents(max(highs)), trend=close > ma5 > ma20,
                 recent_volume=fmean(volumes[-5:]) / fmean(volumes[:-5]),
                 last_volume=volume / median(volumes), relative_volume=row['volumes'][-1] / median(volumes))
    daily['breakout'] = row['price_fen'] > daily['high20']
    daily['volume'] = daily['relative_volume'] >= 1
    daily['bullish'] = close > opening
    daily['breakvol'] = daily['breakout'] and daily['volume']
    daily['morning'] = row['prices'][0] * 100 >= 103 * row['reference_fen']
    daily['bars'] = [[cents(o), cents(h), cents(lo), cents(c), v] for o, h, lo, c, v in bars]
    return daily, 'ok'


def enrich(samples, timeline, prices, actions):
    counts = Counter()
    for i, sample in enumerate(samples):
        prior = timeline[i:i + WINDOW]
        day = timeline[i + WINDOW]
        sample.update(history_start=prior[0], history_end=prior[-1])
        for row in sample['records']:
            daily, reason = features(row, day, prior, prices, actions)
            row.update(daily=daily, daily_status=reason)
            counts[reason] += 1
    return dict(counts)


def shortlist(rows, gain, *, study_setups=False):
    # Freeze one candidate per account before looking at the closing auction.
    eligible = [r for r in rows if r['daily'] and r['price_fen'] < r['upper_fen']
                and r['price_fen'] * 100 >= r['reference_fen'] * (100 + gain)]
    ranked = sorted(eligible, key=lambda r: (-r['gain'], r['code']))
    if study_setups:
        return setups.select(ranked)
    picks = {}
    for model in MODELS:
        first = next((r for r in ranked if model == 'gain' or r['daily'][model]), None)
        picks[model] = [{k: first[k] for k in ('code', 'price_fen', 'gain')}] if first else []
    return picks


def original_first(rows):
    first = transfer.rank(rows, 1, 0, 0)['isolated']
    daily = next(r['daily'] for r in rows if r['code'] == first[0]['code']) if first else None
    return dict(first=first, firstvalid=first if daily else [],
                firstbreak=first if daily and daily['breakout'] else [],
                firstvol=first if daily and daily['breakvol'] else [])


def submission(market, frozen, settings):
    checks = {}
    picks = {}
    for model, items in frozen.items():
        picks[model] = []
        for item in items:
            code = item['code']
            if code not in checks:
                check = strength.submission_check(market, code, settings)
                if check['accepted'] and check['indicative_fen'] * 100 < item['price_fen'] * 99:
                    check.update(accepted=False, reason='weaker_than_signal')
                checks[code] = check
            if checks[code]['accepted']:
                picks[model].append(item)
    return picks, checks


def trading(engine, pool, samples, timeline, prices, settings, gain, split, cohort, *, study_setups=False):
    scenarios_by_name = scenarios(settings)
    models = MODELS + MANUAL if cohort else MODELS
    if study_setups:
        models = setups.MODELS
    accounts = {f'{model}_0955_{case}': AuctionAccount(scenarios_by_name[case], '0955')
                for model in models for case in ('base', 'slip')}
    signals, coverage, probes, previous_rows = [], [], {}, []
    days = timeline[WINDOW:]
    for i, day in enumerate(days):
        rows = samples[i]['records'] if i < len(samples) else []
        held = set(probes).union(*(a.holdings for a in accounts.values()))
        codes = held.union(row['code'] for row in rows)
        yesterday = timeline[i + WINDOW - 1]
        previous = {c: prices[yesterday, c][3] for c in codes if (yesterday, c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, held, settings, subset=codes, previous=previous)
        coverage.append(market.coverage)
        if i:
            risk.settle(market, accounts)
            continuation.settle_samples(market, probes, previous_rows)
        if i == len(samples):
            break
        for row in rows:
            strength.verify_signal(market, row)
        frozen = shortlist(rows, gain, study_setups=study_setups)
        if cohort:
            frozen.update(original_first(rows))
            signal = cohort[i]
            if signal['date'] != str(day) or signal['frozen']['isolated'][:1] != frozen['first']:
                raise ValueError(f'{day} 原手动第一名与分时复核结果不符')
        picks, checks = submission(market, frozen, settings)
        signals.append(dict(date=day, frozen=frozen, checks=checks, picks=picks))
        for name, account in accounts.items():
            account.enter(market, picks[name.split('_', 1)[0]], days[i + 1])
        probes = path_outcomes.orders(market, rows, settings, days[i + 1])
        previous_rows = rows
        if (i + 1) % 20 == 0:
            print(f'{day} 收盘和五档回放完成 {i + 1} 日', file=sys.stderr, flush=True)
    reports = {name: a.report() for name, a in accounts.items()}
    stats = {}
    for name, report in reports.items():
        part = transfer.summary(report, signals, settings.capital * 100, split)
        part['full'].update(cohorts.concentration(report, signals, settings.capital))
        stats[name] = part
    return dict(coverage=coverage, accounts=reports, signals=signals, stats=stats, split=split)


def inputs(report, gain, combine):
    observing = report.get('primary') == observe.OBSERVATION
    samples = report['samples']
    cohort = None
    options = report['settings']
    other_hash = None
    if report.get('primary') in (transfer.PRIMARY, transfer.ISOLATED):
        cohort = report['signals']
        options = options[transfer.ISOLATED]
        if gain != 7 or not cohort or len(cohort) != len(samples):
            raise ValueError('跨池报告须配齐 14:50 名单并指定 --gain 7')
    if combine:
        if not cohort:
            raise ValueError('合并候选需要两份 transfer 报告')
        body = combine.read_bytes()
        other = json.loads(body)
        cohorts.check_inputs(report, other)
        other_hash = sha256(body).hexdigest()
        samples = [dict(left, records=left['records'] + right['records'])
                   for left, right in zip(samples, other['samples'], strict=True)]
        cohort = None
    return samples, options, observing, cohort, other_hash


def study(engine, pool, report, *, gain=3, combine=None, study_setups=False):
    if (report.get('primary') not in (observe.OBSERVATION, continuation.PRIMARY, transfer.PRIMARY,
                                      transfer.ISOLATED, extension.PRIMARY) or report.get('select_only')):
        raise ValueError('请提供完整的 --paths、transfer、extension 或 observe 报告')
    if report['primary'] == extension.PRIMARY:
        if gain != 7:
            raise ValueError('第 361 至 600 名的路径只支持 --gain 7')
        extension.validate(report)
    samples, options, observing, cohort, other_hash = inputs(report, gain, combine)
    if study_setups:
        if observing or gain != 7:
            raise ValueError('形态复核需要有交易规则的报告和 --gain 7')
        cohort = None
    settings = paired.report_settings(dict(settings=options))
    if not settings.auction or settings.count != 5 or not 3 <= gain <= 30:
        raise ValueError('需要 5 个名额的竞价设置，交易涨幅门槛为 3 至 30 个百分点')
    if not samples:
        raise ValueError('缺少信号日')
    dates = [date.fromisoformat(s['date']) for s in samples]
    split = date.fromisoformat(report['split']) if report.get('split') else None
    if split and not dates[0] < split <= dates[-1]:
        raise ValueError('分段日期超出信号范围')
    codes = set()
    for sample in samples:
        rows = [r for r in sample['records'] if r['price_fen'] * 100 >= r['reference_fen'] * 103]
        if len(rows) != len({r['code'] for r in rows}):
            raise ValueError('同日股票重复')
        sample['records'] = rows
        for row in rows:
            if (not row['prices'] or row['prices'][-1] != row['price_fen']
                    or row['band'] != paths.band(row['price_fen'], row['reference_fen'])):
                raise ValueError('涨幅分组或信号价格不一致')
            codes.add(row['code'])
    if not codes:
        raise ValueError('区间内没有涨幅达到 3% 的样本')
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, dates[0], dates[-1], False)
        if dates != days[:-1] or any(s['due'] != str(d) for s, d in zip(samples, days[1:], strict=True)):
            raise ValueError('样本日期不连续或未配对下一交易日')
        timeline, prices, actions, digest = daily_window(conn, days, codes)
    counts = enrich(samples, timeline, prices, actions)
    result = dict(samples=samples, settings=options, daily_sha256=digest,
                  daily_counts=counts, observe_only=observing, gain=gain)
    if other_hash:
        result['combined_sha256'] = other_hash
    if report['primary'] == extension.PRIMARY:
        result['reference_hashes'] = [report['report_sha256'], report['third_sha256']]
    if observing:
        result.update(coverage=report['coverage'], summary=counts)
        if 'rank_start' in report:
            result.update(rank_start=report['rank_start'], rank_end=report['rank_end'])
    else:
        result.update(trading(engine, pool, samples, timeline, prices, settings, gain, split, cohort,
                              study_setups=study_setups))
        primary = 'reset_0955_base' if study_setups else 'breakvol_0955_base'
        result['summary'] = result['stats'][primary]['full']
        if study_setups:
            result['attribution'] = setups.attribution(samples, result['signals'],
                                                      result['accounts']['morning_0955_base'])
    return result


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--gain', type=int, default=3, help='模拟下单最低涨幅，单位为百分点')
    options.add_argument('--combine', type=Path, help='将第三组与输入的第二组合并后每天只选一只')
    options.add_argument('--setups', dest='study_setups', action='store_true', help='复核回调、横盘和量能时段')
    paired.run(study, __doc__, '--paths、transfer、extension 或 observe', options=options)
