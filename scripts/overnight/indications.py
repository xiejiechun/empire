"""按两份隔夜回放的 14:57:40 竞价指示分组，保持原成交股数比较放弃申报的影响。"""
import argparse
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from . import strength, transfer
from .auction import SUBMIT
from .path_outcomes import mean_known
from .portfolio import clock
from .replay import CLOSE_AUCTION, RECHECK


def direction(check, freshness):
    if (not check['accepted']
            or not clock(CLOSE_AUCTION - 1 - freshness) <= check['last_time'] < clock(CLOSE_AUCTION)
            or not clock(max(CLOSE_AUCTION, RECHECK - freshness)) <= check['time'] <= clock(RECHECK)
            or min(check['last_fen'], check['indicative_fen'], check['indicated_shares']) <= 0):
        raise ValueError('缺少申报前及时有效的连续交易或竞价指示')
    change = check['indicative_fen'] - check['last_fen']
    if change == 0:
        return 'flat'
    return 'higher' if change > 0 else 'lower'


def observations(report, name):
    key = name + '_0955_base'
    settings = report['settings'][key]
    if settings != report['settings']['rally_0955_base']:
        raise ValueError('分组账户与主账户设置不一致')
    signals = {s['date']: s for s in report['signals']}
    expected = [(d, r['code']) for d, s in signals.items() for r in s['picks'][name]]
    trades = report['accounts'][key]['trades']
    if expected != [(t['date'], t['code']) for t in trades]:
        raise ValueError('申报名单与原始交易不符')
    rows = []
    for trade in trades:
        day, code = trade['date'], trade['code']
        check = signals[day]['checks'][code]
        if check['code'] != code:
            raise ValueError('原始代码不符')
        if trade['status'] != 'already_held' and trade['auction']['submit'] != clock(SUBMIT):
            raise ValueError('原始报单时点不符')
        group = direction(check, settings['freshness'])
        buy = trade['buy']
        item = dict(date=day, code=code, direction=group, bought=bool(buy), status=trade['status'],
                    value_fen=0, net_fen=0, low_open=None, premium=None, next_bid=None)
        if buy:
            bid = trade['diagnostics']['first_bid_fen'] if trade['diagnostics']['low_open'] is not None else None
            item.update(value_fen=buy['value_fen'], net_fen=trade.get('net_fen'),
                        low_open=trade['diagnostics']['low_open'],
                        premium=trade['auction']['cross_fen'] / check['last_fen'] - 1,
                        next_bid=bid / check['last_fen'] - 1 if bid else None)
        rows.append(item)
    return rows


def summarize(rows):
    bought = [r for r in rows if r['bought']]
    closed = [r for r in bought if r['net_fen'] is not None]
    pnl = [r['net_fen'] for r in closed]
    complete = len(closed) == len(bought)
    value = sum(r['value_fen'] for r in bought)
    return dict(orders=len(rows), bought=len(bought), sold=len(closed), wins=sum(v > 0 for v in pnl),
                trade_days=len({r['date'] for r in bought}), value_fen=value,
                net_fen=sum(pnl) if complete else None,
                per_yuan=sum(pnl) / value if complete and value else None,
                low_open=mean_known(r['low_open'] for r in bought),
                premium=mean_known(r['premium'] for r in bought),
                next_bid=mean_known(r['next_bid'] for r in bought))


def same_day(rows):
    days = defaultdict(list)
    for row in rows:
        if row['bought']:
            days[row['date']].append(row)
    differences = {}
    for date, records in days.items():
        if any(r['net_fen'] is None for r in records):
            continue
        higher = [r['net_fen'] / r['value_fen'] for r in records if r['direction'] == 'higher']
        rest = [r['net_fen'] / r['value_fen'] for r in records if r['direction'] != 'higher']
        if higher and rest:
            differences[date] = fmean(higher) - fmean(rest)
    return differences


def study(report, name):
    rows = observations(report, name)
    periods = dict(full=rows, without_original_best=[r for r in rows if r['date'] not in transfer.ORIGINAL_BEST])
    if report['split']:
        periods['early'] = [r for r in rows if r['date'] < report['split']]
        periods['later'] = [r for r in rows if r['date'] >= report['split']]
    result = {}
    for key, sample in periods.items():
        groups = {group: [r for r in sample if r['direction'] == group] for group in ('lower', 'flat', 'higher')}
        groups.update(all=sample, skip_lower=groups['flat'] + groups['higher'],
                      skip_higher=groups['flat'] + groups['lower'])
        result[key] = {k: summarize(v) for k, v in groups.items()}
    return dict(stats=result, same_day=same_day(rows), records=rows)


def compare(reference, validation):
    if reference['primary'] != strength.PRIMARY or validation['primary'] != transfer.PRIMARY:
        raise ValueError('需要先提供涨停研究报告，再提供跨池回放报告')
    key = 'rally_0955_base'
    dates = [s['date'] for s in reference['signals']]
    if (reference['report_sha256'] != validation['report_sha256'] or reference['split'] != validation['split']
            or reference['settings'][key] != validation['settings'][key]
            or dates != [s['date'] for s in validation['signals']]):
        raise ValueError('两份报告须同源、同区间且账户设置一致')
    return dict(original=dict(always=study(reference, 'checked'), rally=study(reference, 'rally')),
                second=dict(always=study(validation, 'always'), rally=study(validation, 'rally')))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('validation', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    bodies = [path.read_bytes() for path in (args.reference, args.validation)]
    result = compare(*(json.loads(body) for body in bodies))
    result['inputs_sha256'] = [sha256(body).hexdigest() for body in bodies]
    content = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(args.output)


if __name__ == '__main__':
    main()
