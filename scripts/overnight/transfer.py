"""将成交额排名按每 120 只分组，用第一组涨停数量、量能和联动信号检验其他组。"""
import argparse
import sys
from dataclasses import asdict
from datetime import date
from math import prod

from . import continuation, gaps, paired, path_outcomes, paths, peers, risk, strength
from .auction import AuctionAccount, scenarios
from .replay import SIGNAL, load_market
from .signals import factors

PRIMARY = 'rally_0955_base'
ISOLATED = 'isolated_0955_base'
GATE = 6
ORIGINAL_BEST = ('2026-08-04', '2026-11-23')
MODELS = ('rally', 'always', 'local', 'all', 'linked', 'isolated', 'fading', 'rising',
          'rallylinked', 'rallyisolated', 'rallyfading', 'rallyrising')


def universe(history, day, sample, excluded, group=2):
    if group < 2:
        raise ValueError('第一组仅供参照')
    stop = group * gaps.POOL_SIZE
    pools, profiles = history.shortlist(day, count=stop)
    ordered = pools['turnover']
    leaders = set(ordered[:gaps.POOL_SIZE])
    target = set(ordered[stop - gaps.POOL_SIZE:stop])
    if (len(leaders) != gaps.POOL_SIZE or len(target) != gaps.POOL_SIZE or leaders & target
            or not {r['code'] for r in sample['records']}.issubset(leaders)
            or not {r['code'] for r in excluded}.issubset(leaders)):
        raise ValueError(f'{day} 预选池不足或与原报告不符')
    return leaders, target, profiles


def verified_limits(market, excluded, settings):
    codes = set()
    for item in excluded:
        code = item['code']
        tape = market.tapes.get(code)
        q = tape.anchors[-1] if tape else None
        if (not q or q.price != item['upper_fen'] or market.limits(code)[1] != q.price
                or SIGNAL - q.second != item['age_seconds']
                or factors(code, tape.anchors, market, settings) != 'at_or_beyond_limit'):
            raise ValueError(f'{market.day} {code} 原涨停剔除记录与行情不符')
        codes.add(code)
    return codes


def peer_groups(records, history, leaders, locked):
    if not records:
        return
    series = peers.residuals(history, leaders | {row['code'] for row in records})
    reference = {code: series[code] for code in leaders}
    for row in records:
        code = row['code']
        matches = peers.neighbors(code, {**reference, code: series[code]})
        row['peers'] = [dict(code=c, correlation=r, days=n, at_upper=c in locked) for r, c, n in matches]
        row['linked'] = any(c in locked for _, c, _ in matches) if len(matches) >= 3 else None


def reference_peers(sample, history, leaders, locked, count):
    picks = strength.select(sample['records'], count)['below']
    records = [dict(code=p['code']) for p in picks]
    peer_groups(records, history, leaders, locked)
    return {r['code']: r for r in records}


def rank(records, count, primary_count, local_count):
    groups = strength.select(records, len(records))
    all_high, below = groups['all'], groups['below']
    active = primary_count >= GATE
    picks = dict(always=below[:count], rally=below[:count] if active else [],
                 local=below[:count] if local_count >= GATE else [], all=all_high[:count] if active else [])
    rows = {r['code']: r for r in records}
    for name, key, positive in (('linked', 'linked', True), ('isolated', 'linked', False),
                                ('fading', 'fading', True), ('rising', 'fading', False)):
        selected = [item for item in below if rows[item['code']][key] is positive][:count]
        picks[name] = selected
        picks['rally' + name] = selected if active else []
    return picks


def prepare(market, settings, history, leaders, target, profiles, excluded):
    locked = verified_limits(market, excluded, settings)
    info, eligible = gaps.eligible_rows(market, target, profiles, settings)
    records = []
    for row in eligible.values():
        if paths.band(row['price_fen'], market.reference(row['code'])) != '7+':
            continue
        item = paths.sample(market, row)
        volumes = item['volumes']
        prior = volumes[-3] - volumes[-5]
        recent = volumes[-1] - volumes[-3]
        item.update(prior_shares=prior, recent_shares=recent, fading=recent < prior)
        records.append(item)
    peer_groups(records, history, leaders, locked)
    local_count = len(info['at_upper_1450'])
    frozen = rank(records, settings.count, len(locked), local_count)
    checks = {code: strength.submission_check(market, code, settings)
              for code in sorted({r['code'] for group in frozen.values() for r in group})}
    picks = {k: [r for r in group if checks[r['code']]['accepted']] for k, group in frozen.items()}
    info.update(primary_pool=sorted(leaders), pool=sorted(target), qualified=len(eligible),
                primary_locked=sorted(locked), local_count=local_count, history_end=history.days[-1][0],
                frozen=frozen, checks=checks, picks=picks)
    return info, records


def summary(account, signals, initial, split):
    full = risk.summarize(account, initial, 0, len(signals))
    full.update(strength.concentration(account, signals, initial))
    previous = initial
    kept = []
    for signal, point in zip(signals, account['equity'], strict=True):
        current = point['equity_fen']
        if str(signal['date']) not in ORIGINAL_BEST:
            kept.append(current / previous)
        previous = current
    full['without_original_best'] = prod(kept) - 1
    result = dict(full=full)
    if split:
        pivot = sum(s['date'] < split for s in signals)
        result.update(early=risk.summarize(account, initial, 0, pivot),
                      later=risk.summarize(account, initial, pivot, len(signals)))
    return result


def replay(engine, pool, report, *, group=2):
    if report.get('primary') != continuation.PRIMARY or report['select_only']:
        raise ValueError('请提供 --paths 的完整回放报告')
    settings = paired.report_settings(report)
    if strength.upper_counts(report, settings) is None:
        raise ValueError('原报告缺少 14:50 涨停明细，请重新运行 --paths')
    original = report['samples']
    dates = [date.fromisoformat(s['date']) for s in original]
    split = date.fromisoformat(report['split']) if report.get('split') else None
    _, days, previous, history = risk.calendar_and_history(engine, dates[0], dates[-1], False, split)
    if days[:-1] != dates or any(str(d) != s['due'] for d, s in zip(days[1:], original, strict=True)):
        raise ValueError('原报告日期与当前交易日历不一致')
    accounts = {key + '_0955_base': AuctionAccount(settings, '0955') for key in MODELS}
    accounts['rally_confirmed_base'] = AuctionAccount(settings, 'confirmed')
    for policy in ('0935', '0945', 'confirmed'):
        accounts[f'isolated_{policy}_base'] = AuctionAccount(settings, policy)
    shadows = {k for k, account in accounts.items() if account.policy != '0955'}
    stress = scenarios(settings)
    accounts['rally_0955_slip'] = AuctionAccount(stress['slip'], '0955')
    for name in ('isolated', 'rallyisolated'):
        for scenario in ('slip', 'thin'):
            accounts[f'{name}_0955_{scenario}'] = AuctionAccount(stress[scenario], '0955')
    signals, samples, coverage = [], [], []
    probes, records = {}, []
    for i, day in enumerate(days):
        held = set(probes).union(*(a.holdings for a in accounts.values()))
        subset = held.copy()
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            history.advance(previous, gaps.daily_bars(conn, previous))
            if i < len(original):
                excluded = report['coverage'][i]['at_upper_1450']
                leaders, target, profiles = universe(history, day, original[i], excluded, group)
                subset.update(target)
                subset.update(r['code'] for r in excluded)
            market = load_market(conn, pool, day, held, settings, subset=subset, previous=history.previous)
        coverage.append(market.coverage)
        if i:
            risk.settle(market, accounts, shadows=shadows)
            continuation.settle_samples(market, probes, records)
            samples.append(dict(date=previous, due=day, records=records))
        if i == len(original):
            break
        info, records = prepare(market, settings, history, leaders, target, profiles, excluded)
        info['reference_peers'] = reference_peers(
            original[i], history, leaders, set(info['primary_locked']), settings.count)
        signals.append(info)
        for name, account in accounts.items():
            account.enter(market, info['picks'][name.split('_', 1)[0]], days[i + 1])
        probes = path_outcomes.orders(market, records, settings, days[i + 1])
        previous = day
        if (i + 1) % 10 == 0:
            print(f'{day} 已处理 {i + 1} 日，合格 {info["qualified"]}，上涨至少 7% 共 {len(records)}',
                  file=sys.stderr, flush=True)
    if not any(day['qualified'] for day in signals):
        raise ValueError('新预选池没有合格分时')
    reports = {k: a.report() for k, a in accounts.items()}
    stats = {k: summary(a, signals, settings.capital * 100, split) for k, a in reports.items()}
    primary = PRIMARY if group == 2 else ISOLATED
    return dict(group=group, primary=primary, summary=stats[primary]['full'], stats=stats, accounts=reports,
                signals=signals, samples=samples, coverage=coverage, split=split, original_best=ORIGINAL_BEST,
                settings={k: asdict(a.settings) for k, a in accounts.items()})


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--group', type=int, choices=(2, 3), default=2,
                         help='成交额排序组别，2 为第 121～240 名，3 为第 241～360 名')
    paired.run(replay, __doc__, '--paths', options=options)
