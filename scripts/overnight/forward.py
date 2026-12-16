"""从已核对的合并池报告逐日回放，并以新归档检验固定规则和历史近邻。"""
import argparse
import json
import sys
from datetime import date

from empire.features.market_review.screener import sessions

from . import (
    candles,
    climate,
    continuation,
    forward_signals,
    gaps,
    paired,
    path_outcomes,
    paths,
    risk,
)
from .auction import AuctionAccount, scenarios
from .replay import Settings, calendar, load_market

BASE = 'breadth_0955_base'
SIZE = 7 * gaps.POOL_SIZE


def archive_days(report):
    if (report.get('primary') != 'climate_0955_base' or set(report['groups']) != set(climate.POOLS)
            or report['settings'] != report['joint']['settings']):
        raise ValueError('需要三个成交额池和合并账户的 climate 报告')
    saved = []
    groups = [report['groups'][key]['samples'] for key in climate.POOLS]
    for state, signal, *samples in zip(report['conditions'], report['joint']['signals'], *groups, strict=True):
        day, due = state['date'], samples[0]['due']
        if (signal['date'] != day or not day < due or (saved and saved[-1]['due'] != day)
                or any(s['date'] != day or s['due'] != due for s in samples)):
            raise ValueError('历史信号日或次日错位')
        rows = [r for s in samples for r in s['records']]
        if len(rows) != len({r['code'] for r in rows}):
            raise ValueError(f'{day} 候选重复')
        count, rising = state['known'], state['rising']
        if not 0 <= rising <= count <= gaps.POOL_SIZE:
            raise ValueError('参照组家数越界')
        market = dict(known=count, rising=rising, breadth=rising / count if count else None,
                      active=count >= 100 and rising * 100 >= count * 35)
        if market['active'] != state['flags']['breadth']:
            raise ValueError('历史上涨占比判断不符')
        saved.append(dict(date=day, due=due, records=rows, market=market))
    if not saved:
        raise ValueError('缺少历史信号')
    return saved


def new_universes(engine, start, through):
    _, days, previous, history = risk.calendar_and_history(engine, start, through, True, None)
    if days[0] != start or days[-1] != through:
        raise ValueError('新增范围须首尾都是交易日')
    ranks = {}
    for day in days:
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            history.advance(previous, gaps.daily_bars(conn, previous))
        pools, profiles = history.shortlist(day, count=SIZE)
        codes = pools['turnover']
        if len(codes) != SIZE or len(set(codes)) != SIZE:
            raise ValueError(f'{day} 成交额预选池不足或重复')
        ranks[day] = {c: dict(typical_shares=profiles[c]['typical_shares']) for c in codes}
        previous = day
    return ranks


def prepare(engine, saved, through):
    start = date.fromisoformat(saved[-1]['due'])
    ranks = new_universes(engine, start, through)
    dates = [date.fromisoformat(s['date']) for s in saved] + list(ranks)
    codes = {r['code'] for s in saved for r in s['records']}
    for profiles in ranks.values():
        codes.update(profiles)
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        days = calendar(conn, dates[0], through, False)
        if days[:-1] != dates:
            raise ValueError('历史和新增范围没有连续覆盖交易日历')
        before = sessions(conn, dates[0], forward_signals.LONG - candles.WINDOW)
        timeline, prices, actions, digest = candles.daily_window(conn, list(reversed(before)) + days, codes)
        if len(timeline) != forward_signals.LONG + len(days):
            raise ValueError('缺少起始日前的长期均线资料')
    return timeline, prices, actions, digest, ranks


def fresh_sample(market, profiles, settings, prior, prices, actions):
    ordered = list(profiles)
    leaders, universe = ordered[:gaps.POOL_SIZE], ordered[gaps.POOL_SIZE:]
    if not any(code in market.tapes for code in ordered):
        raise ValueError(f'{market.day} 预选范围尚无五档归档')
    state = gaps.regime(market, leaders, settings)
    info, eligible = gaps.eligible_rows(market, set(universe), profiles, settings)
    records = []
    for code, row in eligible.items():
        if row['price_fen'] * 100 < market.reference(code) * 107:
            continue
        item = paths.sample(market, row)
        daily, reason = candles.features(item, market.day, prior, prices, actions)
        records.append(dict(item, daily=daily, daily_status=reason))
    return dict(market=state, records=records, selection=info, ranks=ordered)


def books(settings):
    cases = scenarios(settings)
    accounts = {f'{name}_0955_{case}': AuctionAccount(cases[case], '0955')
                for name in forward_signals.MODELS for case in ('base', 'slip')}
    for case in ('tight', 'thin'):
        accounts['breadth_0955_' + case] = AuctionAccount(cases[case], '0955')
    return accounts


def pending_orders(market, accounts, picks, due):
    # The final signal is not a completed return. Keep it out of the settled ledger.
    pending = {}
    for key, account in accounts.items():
        shadow = AuctionAccount(account.settings, '0955')
        shadow.cash = account.cash
        shadow.holdings = account.holdings.copy()
        shadow.enter(market, picks[key.split('_')[0]], due)
        pending[key] = shadow.orders
    return pending


def check_prior(accounts, previous):
    for name in (BASE, 'breadth_0955_slip'):
        current = json.loads(json.dumps(accounts[name].report(), default=str))
        if current != previous[name]:
            raise ValueError(f'{name} 历史权益或委托与原报告不符')


def submit(market, sample, library, prior, prices, actions, settings):
    frozen = forward_signals.freeze(sample, library, prior, prices, actions)
    observed = [r for r in sample['records'] if 'factors' in r]
    picks, checks = candles.submission(market, dict(frozen, observed=observed), settings)
    picks.pop('observed')
    for row in observed:
        row['accepted'] = checks[row['code']]['accepted']
    return dict(date=market.day, frozen=frozen, picks=picks, checks=checks)


def study(engine, pool, report, *, through):
    settings = paired.report_settings(report)
    if settings != Settings(auction=True, reaction=30):
        raise ValueError('账户设置与已登记规则不符')
    saved = archive_days(report)
    timeline, prices, actions, digest, ranks = prepare(engine, saved, through)
    accounts = books(settings)
    library = forward_signals.Library(settings.capital * 100 // settings.count)
    days = timeline[forward_signals.LONG:]
    samples, signals, coverage = [], [], []
    probes = {}
    for i, day in enumerate(days[:-1]):
        prior = timeline[i:i + forward_signals.LONG]
        short = prior[-candles.WINDOW:]
        held = set(probes).union(*(a.holdings for a in accounts.values()))
        if day in ranks:
            requested = held.union(ranks[day])
        else:
            requested = held.union(r['code'] for r in saved[i]['records'])
        previous = {k: prices[prior[-1], k][3] for k in requested if (prior[-1], k) in prices}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, held, settings, subset=requested, previous=previous)
        coverage.append(market.coverage)
        if i:
            risk.settle(market, accounts)
            continuation.settle_samples(market, probes, samples[-1]['records'])
            library.reveal(samples[-1], day)
        if i == len(saved):
            check_prior(accounts, report['joint']['accounts'])
        if day in ranks:
            sample = fresh_sample(market, ranks[day], settings, short, prices, actions)
        else:
            source = dict(saved[i], history_end=str(prior[-1]))
            records = climate.candidates(market, source, short, prices, actions, settings)
            sample = dict(market=source['market'], records=records)
        sample.update(date=day, due=days[i + 1], history_end=prior[-1])
        signal = submit(market, sample, library, prior, prices, actions, settings)
        if i < len(saved):
            old = report['joint']['signals'][i]
            if any(signal[k]['breadth'] != old[k]['breadth'] for k in ('frozen', 'picks')):
                raise ValueError(f'{day} 原规则目标或申报变化')
        if day == through:
            orders = pending_orders(market, accounts, signal['picks'], days[i + 1])
            pending = dict(sample=sample, signal=signal, orders=orders)
            break
        for name, account in accounts.items():
            account.enter(market, signal['picks'][name.split('_')[0]], days[i + 1])
        probes = path_outcomes.orders(market, sample['records'], settings, days[i + 1])
        samples.append(sample)
        signals.append(signal)
        if (i + 1) % 10 == 0 or day in ranks:
            print(f'{day} 已回放 {i + 1} 个信号日', file=sys.stderr, flush=True)
    reports = {key: a.report() for key, a in accounts.items()}
    summary = dict(old=len(saved), added=len(samples) - len(saved), pending=through,
                   net=reports[BASE]['summary']['net_return'])
    return dict(primary=BASE, samples=samples, signals=signals, accounts=reports, summary=summary,
                split=report['split'], pending=pending, daily_sha256=digest,
                settings=report['settings'], coverage=coverage)


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--through', type=date.fromisoformat, required=True, help='五档已完成的最后交易日')
    paired.run(study, __doc__, 'climate 合并池', options=options)
