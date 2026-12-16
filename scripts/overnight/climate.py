"""以前一交易日强股的次日早盘、当日市场广度和分时量价决定是否保留第一名。"""
import argparse
import json
import sys
from datetime import date
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from statistics import median

from sqlalchemy import bindparam, text

from . import (
    candles,
    climate_study,
    continuation,
    extension,
    gaps,
    paired,
    path_outcomes,
    paths,
    risk,
    setups,
    strength,
    transfer,
)
from .auction import AuctionAccount, scenarios
from .replay import Settings, calendar, load_market

POOLS = ('original', 'check', 'holdout')
MODELS = ('morning', 'climate', 'breadth', 'premium', 'locked', 'active', 'below', 'steady',
          'climatebelow', 'climatesteady')
EARLY = ('morning', 'climate', 'breadth')


def premium(day, previous):
    """Only yesterday's first two pools, including candidates that never received a fill."""
    changes = []
    total = 0
    for sample in previous:
        if sample['due'] != day or not sample['date'] < day:
            raise ValueError('强股溢价必须来自上一交易日')
        for row in sample['records']:
            if not row['daily']:
                continue
            total += 1
            price = row['morning_fen'][4]
            reference = row['next_reference_fen']
            if price and reference:
                changes.append(Fraction(price - reference, reference))
    measured = len(changes)
    value = median(changes) if changes else None
    enough = measured >= 5 and measured * 5 >= total * 4
    return dict(total=total, known=measured, median=float(value) if value is not None else None,
                sufficient=enough, positive=enough and value > 0)


def environment(day, reference, activity, previous):
    if reference['date'] != str(day):
        raise ValueError('参照组与当天信号错位')
    known, rising = reference['breadth_sample'], reference['rising']
    if not 0 <= rising <= known <= gaps.POOL_SIZE:
        raise ValueError('参照组上涨数无效')
    breadth = known >= 100 and 100 * rising >= 35 * known
    stats = premium(day, previous)
    locked = len(reference['at_upper_1450'])
    active = activity['previous_yuan'] >= activity['prior_median_yuan']
    flags = dict(breadth=breadth, premium=stats['positive'], locked=locked >= transfer.GATE,
                 active=active, climate=breadth and stats['positive'])
    return dict(date=day, known=known, rising=rising, locked=locked, activity=activity,
                premium=stats, flags=flags)


def freeze(rows, flags):
    ranked = candles.shortlist(rows, 7, study_setups=True)
    leader = ranked['morning']
    steady = False
    for row in rows:
        if 'setup' in row:
            prices = row['prices']
            floor = prices[setups.FIRST_HALF_HOUR]
            row['steady'] = row['setup']['early'] and min(prices[setups.MIDDAY], prices[-1]) >= floor
            if leader and row['code'] == leader[0]['code']:
                steady = row['steady']
    below = bool(ranked['below'])
    keep = dict(morning=True, **flags, below=below, steady=steady,
                climatebelow=flags['climate'] and below, climatesteady=flags['climate'] and steady)
    return {model: leader if keep[model] else [] for model in MODELS}


def inputs(latest, originals, ranks, panel, rank_hash):
    original, check = originals
    extension.validate(latest)
    if (latest['primary'] != extension.NEXT or ranks['primary'] != 'shape_universe'
            or panel['primary'] != 'shape_panel' or panel['report_sha256'] != rank_hash
            or latest['after_sha256'] != check['report_sha256']
            or latest['second_sha256'] != latest['report_sha256']):
        raise ValueError('需要同源的三个交易池与参照池')
    parents = [latest['report_sha256'], latest['third_sha256']]
    if (parents != [original['report_sha256'], original['combined_sha256']]
            or parents != check['reference_hashes']
            or parents != [ranks['sources']['second'], ranks['sources']['third']]):
        raise ValueError('前 360 名来源不一致')
    if any(r['settings'] != latest['settings'] or r['split'] != latest['split']
           for r in (*originals, ranks, panel)):
        raise ValueError('账户设置或分段不同')
    if any(r['observe_only'] or r['gain'] != 7 for r in originals):
        raise ValueError('前两池须为 7% 早盘强势回放')
    refs = []
    groups = [r['samples'] for r in (*originals, latest)]
    for a, b, c, rank, base in zip(*groups, ranks['ranks'], panel['groups']['reference'], strict=True):
        day, due = c['date'], c['due']
        if (not rank['as_of'] < day < due or any((s['date'], s['due']) != (day, due)
                for s in (a, b, rank, base)) or any(s['history_end'] != rank['as_of'] for s in (a, b, c))):
            raise ValueError(f'{day} 预选日或次日错位')
        codes = rank['codes'] + b['pool'] + c['pool']
        if len(rank['codes']) != 360 or len(codes) != 840 or len(set(codes)) != 840:
            raise ValueError(f'{day} 股票池数目不符或重叠')
        for sample, start in zip((a, b, c), (120, 360, 600), strict=True):
            names = {r['code'] for r in sample['records']}
            if len(names) != len(sample['records']) or not names <= set(codes[start:start + 240]):
                raise ValueError(f'{day} 样本重复或不在本池')
        selection = base['selection']
        if (selection['shortlist'] != 120 or selection['date'] != day
                or any(r['code'] not in codes[:120] for r in selection['at_upper_1450'])):
            raise ValueError(f'{day} 参照组不匹配')
        versions = panel['audit']['replay_hashes'][day]
        refs.append((selection, {k: versions[k] for k in codes[:120] if k in versions}))
    return groups, refs


def verify_reference(conn, day, codes, expected):
    query = text('SELECT unified_code,content_hash FROM yuanhang_level1_day '
                 'WHERE trade_date=:day AND unified_code IN :codes').bindparams(bindparam('codes', expanding=True))
    versions = {k: h.hex() for k, h in conn.execute(query, dict(day=day, codes=codes))}
    if versions != expected:
        raise ValueError(f'{day} 参照组五档版本变化，须重建参照组')


def candidates(market, sample, prior, prices, actions, settings):
    # Rebuild from the tapes, keeping all closing and next-day labels out of today's records.
    if str(prior[-1]) != sample['history_end']:
        raise ValueError('前日日期不一致')
    profiles = {r['code']: dict(typical_shares=r['typical_shares']) for r in sample['records']}
    _, eligible = gaps.eligible_rows(market, set(profiles), profiles, settings)
    rows = []
    for saved in sample['records']:
        strength.verify_signal(market, saved)
        if saved['code'] not in eligible or saved['price_fen'] * 100 < saved['reference_fen'] * 107:
            raise ValueError(f'{market.day} {saved["code"]} 分时资格发生变化')
        row = paths.sample(market, eligible[saved['code']])
        daily, reason = candles.features(row, market.day, prior, prices, actions)
        if 'daily' in saved and saved['daily'] != daily:
            raise ValueError(f'{market.day} {saved["code"]} 日 K 变化')
        row.update(daily=daily, daily_status=reason)
        rows.append(row)
    return rows


def accounts(settings):
    cases = scenarios(settings)
    result = {f'{model}_0955_{case}': AuctionAccount(cases[case], '0955')
              for model in MODELS for case in ('base', 'slip')}
    for model in EARLY:
        result[model + '_confirmed_base'] = AuctionAccount(settings, 'confirmed')
    return result


def submit(market, records, state, settings, due, result, book):
    frozen = freeze(records, state['flags'])
    observed = [r for r in records if 'steady' in r]
    picks, checks = candles.submission(market, dict(frozen, observed=observed), settings)
    picks.pop('observed')
    for row in observed:
        row['accepted'] = checks[row['code']]['accepted']
    result['samples'].append(dict(date=market.day, due=due, records=records))
    result['signals'].append(dict(date=market.day, frozen=frozen, checks=checks, picks=picks))
    for name, account in book.items():
        account.enter(market, picks[name.split('_', 1)[0]], due)


def simulate(engine, pool, groups, refs, ranks, settings, timeline, prices, actions):
    days = timeline[candles.WINDOW:]
    books = {key: accounts(settings) for key in (*POOLS, 'joint')}
    results = {key: dict(samples=[], signals=[]) for key in books}
    coverage, conditions, probes, rows = [], [], {}, []
    for i, day in enumerate(days):
        held = set(probes)
        for book in books.values():
            held.update(*(a.holdings for a in book.values()))
        codes = held.copy()
        if i < len(refs):
            codes.update(r['code'] for group in groups for r in group[i]['records'])
        prior = timeline[i:i + candles.WINDOW]
        previous = {c: prices[prior[-1], c][3] for c in codes if (prior[-1], c) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            if i < len(refs):
                verify_reference(conn, day, ranks[i]['codes'][:120], refs[i][1])
            market = load_market(conn, pool, day, held, settings, subset=codes, previous=previous)
        coverage.append(market.coverage)
        if i:
            for book in books.values():
                risk.settle(market, book, shadows=[m + '_confirmed_base' for m in EARLY])
            continuation.settle_samples(market, probes, rows)
        if i == len(refs):
            break
        yesterday = [results[k]['samples'][-1] for k in POOLS[:2]] if i else []
        state = environment(day, refs[i][0], groups[-1][i]['activity'], yesterday)
        conditions.append(state)
        rows = []
        for key, group in zip(POOLS, groups, strict=True):
            records = candidates(market, group[i], prior, prices, actions, settings)
            submit(market, records, state, settings, days[i + 1], results[key], books[key])
            rows.extend(records)
        submit(market, rows, state, settings, days[i + 1], results['joint'], books['joint'])
        probes = path_outcomes.orders(market, rows, settings, days[i + 1])
        if (i + 1) % 10 == 0:
            print(f'{day} 三池回放 {i + 1}/{len(refs)}', file=sys.stderr, flush=True)
    for key, book in books.items():
        results[key]['accounts'] = {name: account.report() for name, account in book.items()}
    return results, coverage, conditions


def study(engine, pool, report, **files):
    loaded, hashes = {}, {}
    for key, path in files.items():
        body = path.read_bytes()
        loaded[key] = json.loads(body)
        hashes[key] = sha256(body).hexdigest()
        del body
    originals = [loaded[k] for k in POOLS[:2]]
    ranks = loaded['ranks']
    groups, refs = inputs(report, originals, ranks, loaded.pop('panel'), hashes['ranks'])
    settings = paired.report_settings(report)
    if settings != Settings(auction=True, reaction=30):
        raise ValueError('需要登记的 10 万元、5 个名额和 30 秒反应设置')
    dates = [date.fromisoformat(s['date']) for s in report['samples']]
    split = date.fromisoformat(report['split'])
    codes = {r['code'] for group in groups for s in group for r in s['records']}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, dates[0], dates[-1], False)
        if (dates != days[:-1] or not dates[0] < split <= dates[-1]
                or any(s['due'] != str(d) for s, d in zip(report['samples'], days[1:], strict=True))):
            raise ValueError('信号日或次日与交易日历不符')
        timeline, prices, actions, digest = candles.daily_window(conn, days, codes)
    results, coverage, conditions = simulate(engine, pool, groups, refs, ranks['ranks'],
                                            settings, timeline, prices, actions)
    for key, prior in zip(POOLS[:2], originals, strict=True):
        climate_study.verify(results[key], prior)
    for result in results.values():
        result.update(settings=report['settings'], split=split)
        climate_study.analyze(result, conditions, MODELS, EARLY)
    joint = results.pop('joint')
    del joint['samples']  # The same stock days are already stored once under their own pools.
    summary = {key: result['stats']['climate_0955_base']['full'] for key, result in results.items()}
    return dict(primary='climate_0955_base', settings=report['settings'], split=split,
                groups=results, joint=joint, conditions=conditions, coverage=coverage, sources=hashes,
                daily_sha256=digest, matched=climate_study.matched(results), summary=summary)


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    for name in ('original', 'check', 'ranks', 'panel'):
        options.add_argument('--' + name, type=Path, required=True)
    paired.run(study, __doc__, '第 601 至 840 名 extension', options=options)
