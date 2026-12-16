"""Rolling cohort study from a 14:50 gain to the next session's price and volume."""
import sys
from collections import deque
from dataclasses import asdict
from time import perf_counter

from . import path_outcomes, paths, risk
from .auction import AuctionAccount, scenarios
from .gaps import daily_bars, eligible_rows, regime
from .replay import load_market

PRIMARY = 'positive_0955_base'
MODELS = ('gain', 'price', 'joint', 'positive', 'ungated', 'one', 'five')


def accounts_for(settings):
    accounts = {f'{key}_0955_base': AuctionAccount(settings, '0955') for key in MODELS}
    for policy in ('0935', 'confirmed'):
        accounts[f'positive_{policy}_base'] = AuctionAccount(settings, policy)
    stress = scenarios(settings)
    for name in ('slip', 'thin'):
        accounts['positive_0955_' + name] = AuctionAccount(stress[name], '0955')
    return accounts


def comparison(accounts, signals, split, settings):
    periods = {'full': (0, len(signals))}
    if split:
        pivot = sum(s['date'] < split for s in signals)
        periods.update(early=(0, pivot), later=(pivot, len(signals)))
    result = {}
    for name, (start, end) in periods.items():
        stats = {key: risk.summarize(a, settings.capital * 100, start, end) for key, a in accounts.items()}
        main = stats[PRIMARY]
        checks = dict(positive=main['net'] > 0, without_best=main['without_best'] > 0,
                      stressed=stats['positive_0955_slip']['net'] > 0,
                      beats_gain=main['net'] > stats['gain_0955_base']['net'],
                      beats_price=main['net'] > stats['price_0955_base']['net'],
                      sold=main['bought'] > 0 and main['bought'] == main['sold'])
        result[name] = dict(stats=stats, checks=checks)
    return result


def settle_samples(market, probes, records):
    # A standalone sample with a share conversion cannot provide a cash label.
    ordinary = {}
    for code, probe in probes.items():
        action = market.actions.get(code)
        if probe.holdings and action and (action[1] or action[2]):
            probe.orders[0]['status'] = 'share_action_unknown'
        else:
            ordinary[code] = probe
    risk.settle(market, ordinary)
    path_outcomes.resolve(market, records, probes)


def simulate(engine, pool, start, end, settings, select_only, split=None, *, gain=3):
    if not 0 <= gain <= 30:
        raise ValueError('涨幅门槛须为 0～30 个百分点')
    now, days, previous, history = risk.calendar_and_history(
        engine, start, end, select_only, split, warmup=paths.WINDOW)
    accounts = {} if select_only else accounts_for(settings)
    budget = settings.capital * 100 // settings.count
    learn = deque(maxlen=paths.WINDOW)
    signals, samples, coverage = [], [], []
    probes, records = {}, []
    for i, day in enumerate(days):
        started = perf_counter()
        held = set(probes).union(*(a.holdings for a in accounts.values()))
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            history.advance(previous, daily_bars(conn, previous))
            pools, profiles = history.shortlist(day)
            codes = set(pools['turnover'])
            market = load_market(conn, pool, day, held, settings,
                                 subset=codes | held, previous=history.previous)
        coverage.append(market.coverage)
        if i:
            settle_samples(market, probes, records)
            learn.append(paths.examples(previous, records, budget))
            samples.append(dict(date=previous, due=day, records=records))
        if i > paths.WINDOW:
            risk.settle(market, accounts, shadows=('positive_confirmed_base',))
        clock = perf_counter()
        info, rows = eligible_rows(market, codes, profiles, settings)
        market.coverage['at_upper_1450'] = info['at_upper_1450']
        items = [paths.sample(market, row) for row in rows.values()]
        info.update(regime=regime(market, codes, settings), pool=len(items),
                    history_start=history.days[0][0], history_end=previous)
        if i >= paths.WINDOW:
            picks = paths.rank(items, learn, gain / 100, info['regime']['active'], settings.count)
            info.update(training_start=days[i - paths.WINDOW], training_end=previous,
                        calculation_s=round(perf_counter() - clock, 4), picks=picks)
            if select_only or i < len(days) - 1:
                signals.append(info)
                for key, account in accounts.items():
                    account.enter(market, picks[key.split('_', 1)[0]], days[i + 1])
        if i:
            path_outcomes.later(market, records)
        if i < len(days) - 1:
            probes = path_outcomes.orders(market, items, settings, days[i + 1])
            records = items
        previous = day
        print(f"{day} 预选 {len(codes)} 合格 {len(items)} 缺 {len(info['absent'])} "
              f"用时 {perf_counter() - started:.1f}s", file=sys.stderr, flush=True)

    if not any(s['pool'] for s in signals):
        raise ValueError('所选信号日无有效分时')
    reports = {k: a.report() for k, a in accounts.items()}
    report = dict(as_of=now.isoformat(), settings=asdict(settings), gain_pct=gain, primary=PRIMARY,
                  split=split, select_only=select_only, coverage=coverage, samples=samples,
                  signals=signals, accounts=reports)
    if accounts:
        report.update(pending=info, groups=path_outcomes.groups(samples),
                      comparison=comparison(reports, signals, split, settings),
                      stress={k: asdict(a.settings) for k, a in accounts.items() if not k.endswith('_base')})
    return report


def print_report(report):
    for name, section in report.get('comparison', {}).items():
        main = section['stats'][PRIMARY]
        print(f"{name} 成交 {main['trade_days']}/{main['days']} 天，扣费收益 {main['net']:+.2%}，"
              f"最大回撤 {main['drawdown']:.2%}，检查 {section['checks']}")
    latest = report.get('pending') or report['signals'][-1]
    print(latest['date'], '14:50 历史名单与模拟限价（元）')
    print(' '.join(f"{r['code']} {r['limit_fen']/100:.2f}" for r in latest['picks']['positive']) or '空仓')
