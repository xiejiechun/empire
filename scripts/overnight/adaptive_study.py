"""逐日学习动态卖点，审计同股数的净损益、成交时刻与未清仓。"""
import argparse
import csv
import json
from collections import Counter, deque
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from . import adaptive_model as model
from . import setup_study
from .local_check import rounded
from .portfolio import clock
from .replay import OPEN

FIXED = {'force': model.FORCE, '0930': OPEN, '0935': OPEN + 300, '0945': OPEN + 900}
RULES = (*FIXED, *model.GROUPS, 'slow', 'slip', 'force_slip', 'confirmed', 'confirmed_slow',
         'gated', 'gated_slow', 'persistent', 'persistent_slow')


def cash(order, sell, stress):
    value = order['value_fen']
    fees = order['fees_fen']
    if sum(p * n for p, n in order['levels_fen']) != value or sum(n for _, n in order['levels_fen']) != order['shares']:
        raise ValueError('成交量额不符')
    expected = dict(commission=max(500, rounded(value, '.00025')), transfer=rounded(value, '.00001'),
                    stamp=rounded(value, '.0005') if sell else 0, slippage=rounded(value, '.0002'))
    net = (value if sell else -value) - sum(expected.values())
    if expected != fees or net != order['cash_delta_fen']:
        raise ValueError('成交费用不符')
    if stress:
        net += fees['slippage'] - rounded(value, '.0005')
    return net


def execute(row, order, rule, choices):
    if rule in FIXED or rule == 'force_slip':
        start = FIXED.get(rule, model.FORCE)
        reason = 'fixed'
    else:
        choice = choices['full' if rule in ('slow', 'slip') else rule.removesuffix('_slow')]
        start = model.ready_time(choice['node'], 60 if rule.endswith('slow') else 30)
        reason = choice['reason']
    buy = order['buy']
    sale = row['executions'][str(buy['shares'])][clock(start)]
    return settle_sale(order, sale, start, reason, stress=rule in ('slip', 'force_slip'))


def settle_sale(order, sale, start, reason, *, stress):
    buy = order['buy']
    delta = cash(buy, False, stress) + order['dividend_fen']
    remaining = buy['shares']
    last = None
    for fill in sale['sales']:
        last = fill['time']
        if not clock(start) <= last <= clock(model.CUTOFF):
            raise ValueError('卖出超出允许时间')
        remaining -= fill['shares']
        delta += cash(fill, True, stress)
    if remaining < 0 or remaining != sale['remaining']:
        raise ValueError('持仓股数不符')
    return dict(reason=reason, ready=clock(start), last=last, remaining=remaining,
                status=sale['status'], net_fen=delta if not remaining else None)


def walk(panel):
    lookup = {key: {t['date']: t for t in trades} for key, trades in panel['ledgers'].items()}
    result = {key: [] for key in lookup}
    history = model.History()
    prior_confirmed = deque(maxlen=20)
    broad = []
    training = []
    for i, today in enumerate(panel['days']):
        if not today['date'] < today['due'] or i and panel['days'][i - 1]['due'] != today['date']:
            raise ValueError('信号和结算日期不连续')
        fits = history.train(today['due'])
        gate = model.activate(prior_confirmed)
        training.append(dict(due=today['due'], prior_end=history.days[-1][0] if history.days else None,
                             days=len(history.days), full=fits['full'], gate=gate))
        rows = {r['code']: r for r in today['rows']}
        if len(rows) != len(today['rows']):
            raise ValueError('同日同股重复')
        decisions = {code: model.decide(r['x'], fits['full']) for code, r in rows.items()}
        confirmed = {code: model.decide(r['x'], fits['full'], mode='confirmed') for code, r in rows.items()}
        persistent = {code: model.decide(r['x'], fits['full'], mode='persistent') for code, r in rows.items()}
        for key in lookup:
            order = lookup[key].pop(today['date'], None)
            if not order:
                continue
            if order['due'] != today['due']:
                raise ValueError('原账户的卖出日期不符')
            code = order['code']
            row = rows[code]
            checked = confirmed[code] if gate['active'] else dict(node=None, reason='inactive', path=[])
            choices = dict(full=decisions[code], confirmed=confirmed[code], gated=checked, persistent=persistent[code])
            for group in ('intraday', 'no_call', 'no_daily'):
                choices[group] = model.decide(row['x'], fits[group])
            exits = {name: execute(row, order, name, choices) for name in RULES}
            result[key].append(dict(date=today['date'], due=today['due'], code=code, index=i,
                                    buy=order['buy'], auction=row['auction'], decisions=choices,
                                    exits=exits, previous_last=order['sales'][-1]['time'] if order['sales'] else None))
        # Reveal the complete day's labels to the next session only.
        prior_confirmed.append([rows[code]['y'][choice['node']] for code, choice in confirmed.items()
                                if choice['node'] is not None])
        if i >= model.WARMUP:
            for code, choice in decisions.items():
                node = choice['node']
                row = rows[code]
                diff = row['y'][node] if node is not None else 0
                if node is None and row['forced_remaining']:
                    diff = None
                check = confirmed[code]['node']
                sustained = persistent[code]['node']
                broad.append(dict(date=today['date'], code=code, reason=choice['reason'], difference=diff,
                                  confirmed=check, confirmed_diff=row['y'][check] if check is not None else None,
                                  persistent=sustained,
                                  persistent_diff=row['y'][sustained] if sustained is not None else None,
                                  enabled=gate['active']))
        history.reveal(today)
    if any(lookup.values()):
        raise ValueError('存在未回放的历史买单')
    return result, training, broad


def stats(trades, rule, capital):
    compare = 'force_slip' if rule == 'slip' or rule.endswith('_slip') else 'force'
    outcomes = [t['exits'][rule] for t in trades]
    known = [x['net_fen'] for x in outcomes if not x['remaining']]
    delta = []
    for trade, sale in zip(trades, outcomes, strict=True):
        other = trade['exits'][compare]
        if not sale['remaining'] and not other['remaining']:
            delta.append(sale['net_fen'] - other['net_fen'])
    paired = len(delta) == len(trades)
    complete = len(known) == len(trades)
    equity = peak = capital
    drawdown = 0
    for v in known:
        equity += v
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    return dict(bought=len(trades), sold=len(known), wins=sum(v > 0 for v in known),
                reasons=dict(Counter(x['reason'] for x in outcomes)), remaining=sum(x['remaining'] for x in outcomes),
                net_fen=sum(known) if complete else None, drawdown=drawdown if complete else None,
                gains=sum(v for v in known if v > 0), losses=sum(v for v in known if v < 0),
                improvement=sum(delta) if paired else None, better=sum(v > 0 for v in delta),
                worse=sum(v < 0 for v in delta), without_best=sum(delta) - max(delta) if paired and delta else None,
                latest=max((s['last'] for s in outcomes if s['last']), default=None))


def compare_days(days, trades, capital, policy='full', *, baseline='force'):
    if any(t['exits'][rule]['remaining'] for t in trades for rule in (policy, baseline)):
        return None
    by_day = {t['date']: t for t in trades}
    curves = []
    for rule in (policy, baseline):
        nav = capital
        curve = []
        for sample in days:
            trade = by_day.get(sample['date'])
            change = trade['exits'][rule]['net_fen'] if trade else 0
            curve.append(1 + change / nav)
            nav += change
        curves.append(curve)
    return setup_study.paired_blocks(*curves)


def analyze(panel):
    trades, training, broad = walk(panel)
    capital = panel['settings']['capital'] * 100
    summary = {}
    for key, rows in trades.items():
        test = [r for r in rows if r['index'] >= model.WARMUP]
        segments = dict(full=rows, test=test, early=[t for t in test if t['date'] < panel['split']],
                        later=[t for t in test if t['date'] >= panel['split']])
        summary[key] = {part: {rule: stats(data, rule, capital) for rule in RULES}
                        for part, data in segments.items()}
        summary[key]['paired'] = {rule: compare_days(panel['days'][model.WARMUP:], test, capital, rule)
                                  for rule in ('full', 'confirmed', 'persistent')}
    known = [r['difference'] for r in broad if r['difference'] is not None]
    return dict(summary=summary, trades=trades, training=training, broad=broad,
                potential=dict(total=len(broad), known=len(known), mean=fmean(known) if known else None,
                               reasons=dict(Counter(r['reason'] for r in broad))))


def export(result, stream):
    writer = csv.writer(stream)
    writer.writerow(['买入规则', '卖出规则', '信号日', '卖出日', '预热期', '股票', '股数', '竞价成交价(分)', '竞价成交量',
                     '判断时刻', '可用历史数', '预计提前卖出收益差', '动作', '最早执行', '末笔成交', '剩余股数',
                     '状态', '净损益(分)', '强制退出净损益(分)', '改善(分)'])
    for key, trades in result['trades'].items():
        for t in trades:
            for rule in ('full', 'confirmed', 'gated', 'persistent'):
                trace(writer, key, t, rule)


def trace(writer, key, trade, rule):
    sale, base = trade['exits'][rule], trade['exits']['force']
    difference = None
    if not sale['remaining'] and not base['remaining']:
        difference = sale['net_fen'] - base['net_fen']
    path = trade['decisions'][rule]['path'] or [dict(time=None, n=0, score=None)]
    for i, step in enumerate(path):
        action = ['继续观察'] + [None] * 7
        if i == len(path) - 1:
            action = [sale['reason'], sale['ready'], sale['last'], sale['remaining'], sale['status'],
                      sale['net_fen'], base['net_fen'], difference]
        writer.writerow([key, rule, trade['date'], trade['due'], trade['index'] < model.WARMUP, trade['code'],
                         trade['buy']['shares'], trade['auction']['price'], trade['auction']['shares'],
                         step['time'], step['n'], step['score'], *action])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--csv', required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error('请分别指定新的结果和明细文件')
    body = args.panel.read_bytes()
    result = analyze(json.loads(body))
    result['panel_sha256'] = sha256(body).hexdigest()
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.csv.open('x', encoding='utf-8-sig', newline='') as stream:
        export(result, stream)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(result['summary']['breadth']['test']['full'])
