"""对 --paths 最高涨幅组按当时量能及距高点的距离分组，逐日重新撮合。"""
import sys
from dataclasses import asdict
from datetime import date
from math import prod
from statistics import fmean

from . import continuation, paired, path_outcomes, paths, risk
from .auction import AuctionAccount, scenarios
from .gaps import daily_bars, indication
from .portfolio import clock, executable
from .replay import CLOSE_AUCTION, RECHECK, calendar, load_market

PRIMARY = 'all_0955_base'
MODELS = ('all', 'heavy', 'light', 'near', 'below', 'six', 'eight', 'half', 'deep',
          'untouched', 'reopened', 'room')
CHECKED = {'checked': 'below', 'strict': 'untouched', 'checkedall': 'all'}
ENVIRONMENT = {'rally': ('checked', 6), 'fiveup': ('checked', 5), 'sevenup': ('checked', 7),
               'rallyall': ('checkedall', 6), 'rallyclean': ('strict', 6)}


def limit_groups(row):
    upper = row.get('upper_fen')
    peak = row.get('high_1450_fen')
    if upper is None:
        return []
    groups = []
    if peak is not None and row['price_fen'] <= peak <= upper:
        groups.append('reopened' if peak == upper else 'untouched')
    if row['price_fen'] * 100 < upper * 99:
        groups.append('room')
    return groups


def select(records, count):
    groups = {key: [] for key in MODELS}
    for row in sorted(records, key=lambda r: (-r['gain'], r['code'])):
        if row['gain'] < 0.06 or ('upper_fen' in row and row['price_fen'] >= row['upper_fen']):
            continue
        high = max(row['prices'])
        drop = (high - row['price_fen']) * 1000
        below = drop > high * 10
        names = ['six'] if below else []
        if row['band'] == paths.BANDS[-1]:
            quantity = 'heavy' if row['volumes'][-1] >= row['typical_shares'] else 'light'
            names.extend(('all', quantity, 'below' if below else 'near'))
            if below:
                names.extend(limit_groups(row))
            if below and row['gain'] >= 0.08:
                names.append('eight')
            if drop > high * 5:
                names.append('half')
            if drop > high * 15:
                names.append('deep')
        entry = {k: row[k] for k in ('code', 'price_fen', 'limit_fen', 'gain')}
        for key in names:
            if len(groups[key]) < count:
                groups[key].append(entry)
    return groups


def submission_check(market, code, settings):
    """Veto only. A later closing print cannot alter this decision."""
    tape = market.tapes[code]
    low, upper = market.limits(code)
    result = dict(code=code, accepted=False, upper_fen=upper)
    q = tape.continuous_end
    if not q or not 0 <= CLOSE_AUCTION - 1 - q.second <= settings.freshness or q.volume <= 0:
        return dict(**result, reason='stale_continuous')
    result.update(last_time=clock(q.second), last_fen=q.price)
    if q.price == upper:
        return dict(**result, reason='continuous_upper')
    _, reason = executable(market, code, q, False)
    if reason or market.halted(code, RECHECK):
        return dict(**result, reason=reason or 'suspended')
    result.update(indication(tape, settings))
    if 'reason' in result:
        return result
    price = result['indicative_fen']
    if not low <= price < upper:
        return dict(**result, reason='indicative_upper' if price == upper else 'invalid_price')
    result.update(accepted=True, reason='ok')
    return result


def confirm(market, picks, settings):
    codes = {r['code'] for key in CHECKED.values() for r in picks[key]}
    checks = {code: submission_check(market, code, settings) for code in sorted(codes)}
    for key, source in CHECKED.items():
        picks[key] = [r for r in picks[source] if checks[r['code']]['accepted']]
    return checks


def upper_counts(report, settings):
    days = report['coverage']
    if not any('at_upper_1450' in day for day in days):
        return None
    counts = {}
    for sample, day in zip(report['samples'], days[:-1], strict=True):
        rows = day.get('at_upper_1450')
        if sample['date'] != day['date'] or rows is None:
            raise ValueError('涨停剔除明细缺日或日期不一致')
        codes = {r['code'] for r in rows}
        if (len(codes) != len(rows) or any(r['code'] in codes for r in sample['records'])
                or any(not 0 <= r['age_seconds'] <= settings.freshness or r['upper_fen'] <= 0 for r in rows)):
            raise ValueError(f"{day['date']} 涨停剔除明细冲突或失效")
        counts[day['date']] = len(codes)
    return counts


def accounts_for(settings, with_counts):
    extra = tuple(ENVIRONMENT) if with_counts else ()
    accounts = {key + '_0955_base': AuctionAccount(settings, '0955') for key in (*MODELS, *CHECKED, *extra)}
    stress = scenarios(settings)
    for model in ('all', 'below'):
        for policy in ('0935', 'confirmed'):
            accounts[f'{model}_{policy}_base'] = AuctionAccount(settings, policy)
        for key in ('slip', 'thin'):
            accounts[f'{model}_0955_{key}'] = AuctionAccount(stress[key], '0955')
    for model in ('untouched', 'reopened', 'room', *CHECKED, *extra):
        accounts[f'{model}_0955_slip'] = AuctionAccount(stress['slip'], '0955')
    if with_counts:
        accounts['rally_confirmed_base'] = AuctionAccount(settings, 'confirmed')
        accounts['rally_confirmed_slip'] = AuctionAccount(stress['slip'], 'confirmed')
    return accounts


def same_day(records, budget):
    """Contrast both sides before the position cap, with unfilled slots in cash."""
    groups = select(records, len(records))
    returns = {row['code']: paths.slot_return(row, budget) for row in records}
    means = {}
    for key in ('below', 'near', 'heavy', 'light', 'untouched', 'reopened'):
        values = [returns[r['code']] for r in groups[key]]
        if values and None not in values:
            means[key] = fmean(values)
    return means


def concentration(account, signals, initial):
    previous = initial
    changes = []
    for day, balance in zip(signals, account['equity'], strict=True):
        equity = balance['equity_fen']
        changes.append((equity / previous - 1, day['date']))
        previous = equity
    changes.sort(reverse=True)
    return dict(best_days=[dict(date=d, net=v) for v, d in changes[:2]],
                without_best_two=prod(1 + v for v, _ in changes[2:]) - 1 if len(changes) > 2 else None)


def verify(market, probes, prior):
    continuation.settle_samples(market, probes, prior)
    for row in prior:
        expected = row['original']
        if any(row[k] != expected[k] for k in ('value_fen', 'status', 'remaining', 'net_fen', 'hit')):
            raise ValueError(f"{market.day} {row['code']} 次日回放与逐股样本不符")


def verify_signal(market, row):
    code = row['code']
    tape = market.tapes.get(code)
    ref = market.reference(code)
    if (not tape or not ref or list(tape.path) != row['prices'] or list(tape.path_volume) != row['volumes']
            or ref != row['reference_fen'] or not tape.anchors[-1] or tape.anchors[-1].price != row['price_fen']):
        raise ValueError(f"{market.day} {code} 分时已变化，请重跑 --paths")
    price = row['price_fen']
    low, upper = market.limits(code)
    if (not low < price < upper or row['gain'] != (price - ref) / ref or row['band'] != paths.band(price, ref)
            or row.get('upper_fen', upper) != upper or row.get('high_1450_fen', tape.high_1450) != tape.high_1450):
        raise ValueError(f"{market.day} {code} 涨幅、触板记录或涨跌停价不符，请重跑 --paths")
    # Older --paths reports can be classified only after reading the original snapshots.
    row.update(upper_fen=upper, high_1450_fen=tape.high_1450)


def replay(engine, pool, report):
    if report.get('primary') != continuation.PRIMARY or report['select_only']:
        raise ValueError('请提供 --paths 完整回测报告')
    settings = paired.report_settings(report)
    samples = report['samples']
    dates = [date.fromisoformat(s['date']) for s in samples]
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, dates[0], dates[-1], False)
    if days[:-1] != dates or any(str(d) != s['due'] for d, s in zip(days[1:], samples, strict=True)):
        raise ValueError('原逐股样本与当前日历不一致')
    counts = upper_counts(report, settings)
    accounts = accounts_for(settings, counts is not None)
    shadows = {name for name, account in accounts.items() if account.policy == 'confirmed'}
    prior, probes = [], {}
    signals, coverage = [], []
    checked = 0
    for i, day in enumerate(days):
        records = samples[i]['records'] if i < len(samples) else []
        rows = [r for r in records if r['gain'] >= 0.06]
        held = set(probes).union(*(a.holdings for a in accounts.values()))
        subset = held | {r['code'] for r in rows}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            previous = {k: v[1] for k, v in daily_bars(conn, days[i - 1]).items()} if i else None
            market = load_market(conn, pool, day, held, settings, subset=subset, previous=previous)
        coverage.append(market.coverage)
        if i:
            risk.settle(market, accounts, shadows=shadows)
            verify(market, probes, prior)
            checked += len(prior)
        if i == len(samples):
            break
        for row in rows:
            verify_signal(market, row)
        picks = select(rows, settings.count)
        checks = confirm(market, picks, settings)
        count = counts[str(day)] if counts is not None else None
        if count is not None:
            for key, (source, threshold) in ENVIRONMENT.items():
                picks[key] = picks[source] if count >= threshold else []
        signals.append(dict(date=day, picks=picks, checks=checks, upper_count=count))
        for key, account in accounts.items():
            account.enter(market, picks[key.split('_', 1)[0]], days[i + 1])
        prior = [dict(code=r['code'], price_fen=r['price_fen'], reference_fen=r['reference_fen'],
                      original=r) for r in rows]
        probes = path_outcomes.orders(market, prior, settings, days[i + 1])
        if (i + 1) % 10 == 0:
            print(f'{day} 已核对 {checked} 个股票日', file=sys.stderr, flush=True)
    reports = {k: a.report() for k, a in accounts.items()}
    split = report['split']
    periods = {'full': (0, len(signals)), 'evaluation': (paths.WINDOW, len(signals))}
    if split:
        pivot = sum(s['date'] < split for s in samples)
        periods.update(early=(0, pivot), later=(pivot, len(signals)))
    stats = {period: {k: risk.summarize(a, settings.capital * 100, start, end) for k, a in reports.items()}
             for period, (start, end) in periods.items()}
    initial = settings.capital * 100
    for key, account in reports.items():
        stats['full'][key].update(concentration(account, signals, initial))
    contrasts = [dict(date=s['date'], **same_day(s['records'], initial // settings.count)) for s in samples]
    return dict(summary=stats['full'][PRIMARY], primary=PRIMARY, accounts=reports, signals=signals,
                stats=stats, checked=checked, coverage=coverage, split=split, same_day=contrasts,
                settings={key: asdict(a.settings) for key, a in accounts.items()})


if __name__ == '__main__':
    paired.run(replay, __doc__, '--paths')
