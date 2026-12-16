"""用两份已冻结的跨池报告，在同一批五档上比较申报前下跌、开盘止损和单名额。"""
import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from hashlib import sha256
from pathlib import Path

from . import cohorts, paired, risk, strength, transfer
from .auction import AuctionAccount, scenarios
from .replay import calendar, load_market

NAMES = ('second', 'third')


def accounts_for(settings):
    slip = scenarios(settings)['slip']
    accounts = {
        transfer.ISOLATED: AuctionAccount(settings, '0955'),
        'isolated_stop_base': AuctionAccount(settings, 'stop'),
    }
    for model in ('floor', 'first', 'firstfloor'):
        accounts[f'{model}_0955_base'] = AuctionAccount(settings, '0955')
        accounts[f'{model}_0955_slip'] = AuctionAccount(slip, '0955')
    return accounts


def verify_picks(market, signal, settings):
    frozen = signal['frozen']['isolated']
    checks = signal['checks']
    eligible, floor = [], []
    for item in frozen:
        code = item['code']
        check = strength.submission_check(market, code, settings)
        quote = market.tapes[code].anchors[-1]
        if (not quote or quote.price != item['price_fen'] or quote.price >= market.limits(code)[1]
                or check != checks[code]):
            raise ValueError(f'{market.day} {code} 信号或竞价指示已变化')
        if check['accepted']:
            eligible.append(item)
            if check['indicative_fen'] * 100 >= item['price_fen'] * 99:
                floor.append(item)
    if eligible != signal['picks']['isolated']:
        raise ValueError(f'{market.day} 原申报名单不一致')
    first = frozen[:1] if frozen and checks[frozen[0]['code']]['accepted'] else []
    return dict(isolated=eligible, floor=floor, first=first, firstfloor=[item for item in first if item in floor])


def summarize(accounts, signals, original, initial, split):
    reports = {key: account.report() for key, account in accounts.items()}
    baseline = json.loads(json.dumps(reports[transfer.ISOLATED], default=str))
    if baseline != original['accounts'][transfer.ISOLATED]:
        raise ValueError('原账户按冻结名单重算的成交或权益有变化，请先复核行情')
    stats = {}
    for key, report in reports.items():
        stats[key] = transfer.summary(report, signals, initial * 100, split)
        stats[key]['full'].update(cohorts.concentration(report, signals, initial))
    return dict(accounts=reports, signals=signals, stats=stats)


def replay(engine, pool, reference, *, validation):
    body = validation.read_bytes()
    third = json.loads(body)
    cohorts.check_inputs(reference, third)
    reports = dict(second=reference, third=third)
    settings = paired.report_settings(dict(settings=reference['settings'][transfer.ISOLATED]))
    if settings.count != 5:
        raise ValueError('单名额研究要求原账户有五个等额名额')
    dates = [date.fromisoformat(s['date']) for s in reference['signals']]
    split = date.fromisoformat(reference['split']) if reference['split'] else None
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, dates[0], dates[-1], False)
    if dates != days[:-1] or str(days[-1]) != reference['samples'][-1]['due']:
        raise ValueError('交易日历已变化')
    accounts = {name: accounts_for(settings) for name in NAMES}
    signals = {name: [] for name in NAMES}
    coverage = []
    for i, day in enumerate(days):
        held = set().union(*(a.holdings for group in accounts.values() for a in group.values()))
        codes = set(held)
        if i < len(dates):
            for report in reports.values():
                codes.update(x['code'] for x in report['signals'][i]['frozen']['isolated'])
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, held, settings, subset=codes)
        coverage.append(market.coverage)
        for name, group in accounts.items():
            if i:
                risk.settle(market, group, shadows=('isolated_stop_base',))
            if i < len(dates):
                picks = verify_picks(market, reports[name]['signals'][i], settings)
                signals[name].append(dict(date=day, picks=picks))
                for key, account in group.items():
                    account.enter(market, picks[key.split('_', 1)[0]], days[i + 1])
        if (i + 1) % 20 == 0:
            print(f'{day} 核对完成 {i + 1} 日', file=sys.stderr, flush=True)
    results = {name: summarize(accounts[name], signals[name], reports[name], settings.capital, split)
               for name in NAMES}
    return dict(**results, coverage=coverage, split=split, validation_sha256=sha256(body).hexdigest(),
                settings={k: asdict(a.settings) for k, a in accounts['third'].items()},
                summary=results['third']['stats']['floor_0955_base']['full'])


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--validation', type=Path, required=True, help='第 241 至 360 名回放')
    paired.run(replay, __doc__, '第 121 至 240 名', options=options)
