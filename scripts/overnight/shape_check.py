"""离线核对名单、回放标签、各账户现金与费用，导出自然入选及全部反例。"""
import argparse
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

from . import local_check, local_factors, multiday, paths, shape_factors, shape_transfer
from .shape_panel import PLAN, POOLS
from .shape_transfer import EXITS, MODELS, PRIMARY

POOL_NAMES = dict(transfer='121至360', reference='前120')
NAMES = dict(rolling='滚动缩量后放量', dry='缩量后放量', support='再加午后走强',
             fade='再加早盘回落', gain='全池涨幅第一', timed='同步涨幅第一')
FACTORS = dict(pullback='多日缩量回调', tight='横盘收窄', retest='突破回踩', dry_expand='缩量后放量',
               rise_dry='价涨量缩', flat_active='价稳量增', high5='近5日高位', high10='近10日高位',
               high20='近20日高位', morning_fade='早盘冲高回落', afternoon_base='午后企稳',
               late_mild='尾盘温和放量', pm_strength='午后价量走强')


def check_fill(order, sell, slip):
    value = sum(p * n for p, n in order['levels_fen'])
    assert value == order['value_fen'] and sum(n for _, n in order['levels_fen']) == order['shares']
    costs = dict(commission=max(500, local_check.rounded(value, '.00025')),
                 transfer=local_check.rounded(value, '.00001'),
                 stamp=local_check.rounded(value, '.0005') if sell else 0,
                 slippage=local_check.rounded(value, slip / 10000))
    assert order['fees_fen'] == costs
    assert order['cash_delta_fen'] == (value if sell else -value) - sum(costs.values())


def check_account(account, key, signals, settings):
    model, policy, case = key.rsplit('_', 2)
    ledger = {t['date']: t for t in account['trades']}
    assert len(ledger) == len(account['trades'])
    cash = peak = settings['capital'] * 100
    slip = Decimal(settings['slippage_bps']) + (3 if case == 'slip' else 0)
    counts = Counter()
    drawdown = 0
    for s, point in zip(signals, account['equity'], strict=True):
        trade = ledger.get(s['date'])
        assert bool(trade) == bool(s['picks'][model])
        if trade:
            counts['orders'] += 1
            assert trade['code'] == s['picks'][model][0]['code'] and trade['due'] == s['due']
            assert trade['budget_fen'] == cash // settings['count']
        if trade and trade['buy']:
            counts['bought'] += 1
            buy, auction = trade['buy'], trade['auction']
            check_fill(buy, False, slip)
            assert auction['submit'] == '14:58:00' and buy['time'] >= '15:00:00'
            assert buy['shares'] <= min(auction['requested'], auction['cross_volume'] // 100)
            assert buy['levels_fen'][0][0] < auction['limit_fen'] and -buy['cash_delta_fen'] <= trade['budget_fen']
            assert trade['remaining'] == buy['shares'] - sum(o['shares'] for o in trade['sales'])
            assert trade['remaining'] >= 0
            delta = buy['cash_delta_fen']
            for sell in trade['sales']:
                check_fill(sell, True, slip)
                assert trade['ready'] <= sell['time'] < '10:00:00'
                if policy == '0955':
                    assert sell['time'] >= '09:55:00'
                delta += sell['cash_delta_fen']
            if 'trigger_time' in trade:
                def seconds(stamp):
                    h, m, sec = map(int, stamp.split(':'))
                    return h * 3600 + m * 60 + sec

                assert seconds(trade['ready']) - seconds(trade['trigger_time']) == (60 if case == 'slow' else 30)
            if not trade['remaining']:
                assert trade['net_fen'] == delta + trade['dividend_fen']
                counts['sold'] += 1
            cash += delta
        assert point['cash_fen'] == cash and point['date'] == s['due']
        equity = cash + point['marked_fen'] + point['receivable_fen']
        assert point['equity_fen'] == equity
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    summary = account['summary']
    assert drawdown == summary['max_drawdown'] and summary['net_fen'] == equity - settings['capital'] * 100
    assert (counts['orders'], counts['bought'], counts['sold']) == (
        summary['orders'], summary['bought'], summary['sold_by_10'])
    return counts


def check_signals(samples, result, budget):
    expected = shape_transfer.walk(samples, budget)
    fields = ('date', 'due', 'training_start', 'training_end', 'training_due', 'enabled', 'passed', 'frozen')
    by_date = {}
    for sample, forecast, signal in zip(samples[20:], expected, result['signals'], strict=True):
        rows = {r['code']: r for r in sample['records']}
        assert all(signal[k] == forecast[k] for k in fields)
        assert signal['training_end'] < signal['training_due'] == signal['date']
        assert all(r['price_fen'] < r['upper_fen'] for r in rows.values())
        assert len(rows) == signal['complete']
        assert not set(rows).intersection(r['code'] for r in sample['selection']['at_upper_1450'])
        assert bool(signal['passed']['rolling']) == bool(signal['passed']['timed'])
        for model in MODELS:
            codes = signal['passed'][model]
            assert len(set(codes)) == len(codes)
            assert [r['code'] for r in signal['frozen'][model]] == codes[:1]
            assert [r['code'] for r in signal['picks'][model]] == [c for c in codes[:1] if rows[c]['check']['accepted']]
        for c in shape_transfer.chosen(signal):
            assert signal['checks'][c] == rows[c]['check']
            assert all(rows[c][k] == v for k, v in signal['next_observations'][c].items())
        by_date[signal['date']] = rows
    return by_date


def candidate_rows(pool, samples, budget):
    rows = []
    for s in samples:
        for r in s['records']:
            item = dict(股票池=POOL_NAMES[pool], 信号日=s['date'], 次日=s['due'], 代码=r['code'],
                        参考前收分=r['reference_fen'], 信号价分=r['price_fen'], 涨幅=r['gain'],
                        涨停分=r['upper_fen'], **r['shape']['flags'], **r['shape']['values'])
            item.update(复核=r['check']['reason'], 名额状态=r['status'], 买入金额分=r['value_fen'],
                        名额回报=paths.slot_return(r, budget), 净损益分=r['net_fen'], 未清股数=r['remaining'],
                        次日开盘停牌=r['halted_open'], 无回放=r['missing_replay'], 次日参考前收分=r['next_reference_fen'],
                        日线开盘分=r['open_fen'], 首快照分=r['first_fen'], 十分钟完整=r['complete'],
                        首触3时刻=r['first_hit_time'], 峰值分=r['peak_fen'], 峰值时刻=r['peak_time'])
            item.update({f'触及{n}%': multiday.outcome(r, n) for n in (1, 2, 3, 5)})
            for i in range(6):
                item[f'第{i + 1}段末价分'] = r['morning_fen'][i]
                item[f'第{i + 1}段成交股数'] = r['morning_shares'][i]
            rows.append(item)
    return rows


def daily_rows(pool, result, by_date):
    ledgers = {k: {t['date']: t for t in a['trades']} for k, a in result['accounts'].items()}
    rows = []
    for i, signal in enumerate(result['signals']):
        day = signal['date']
        lookup = by_date[day]
        gate = signal['enabled']
        for model in MODELS:
            codes = signal['passed'][model]
            code = codes[0] if codes else None
            source = lookup.get(code, {})
            key = model + '_0955_base'
            point = result['accounts'][key]['equity'][i]
            trade = ledgers[key].get(day, {})
            check = signal['checks'].get(code, {})
            auction, buy = trade.get('auction', {}), trade.get('buy') or {}
            targets = [multiday.outcome(lookup[c], 3) for c in codes]
            row = dict(股票池=POOL_NAMES[pool], 规则=NAMES[model], 信号日=day, 结算日=signal['due'],
                       可比数=signal['complete'], 自然过关数=len(codes), 全部过关代码=';'.join(codes),
                       自然触及3数=targets.count(True), 自然未知数=targets.count(None), 唯一目标=code,
                       信号价分=source.get('price_fen'), 复核=check.get('reason'), 指示价分=check.get('indicative_fen'),
                       申报时刻=auction.get('submit') if auction.get('requested') else None,
                       申报股数=auction.get('requested', 0), 限价分=auction.get('limit_fen'), 竞价增量股=auction.get('cross_volume'),
                       买入股数=buy.get('shares', 0), 买入价分=auction.get('cross_fen') if buy else None,
                       状态=trade.get('status', '复核放弃' if code else '空仓'), 次日开盘分=source.get('open_fen'),
                       次日参考前收分=source.get('next_reference_fen'), 目标触及3=source.get('hit'),
                       首触3时刻=source.get('first_hit_time'), 峰值分=source.get('peak_fen'),
                       峰值时刻=source.get('peak_time'), 卖出时刻=';'.join(s['time'] for s in trade.get('sales', [])),
                       卖出价分及股数=';'.join(f'{p}×{n}' for sale in trade.get('sales', []) for p, n in sale['levels_fen']),
                       未卖股数=trade.get('remaining', 0), 净损益元=trade['net_fen'] / 100 if 'net_fen' in trade else None,
                       结算权益元=point['equity_fen'] / 100, 训练起=signal['training_start'], 训练止=signal['training_end'],
                       滚动启用=gate['active'], 历史例数=gate['n'], 历史天数=gate['days'], 历史触及率=gate['rate'],
                       历史全池触及率=gate['baseline'], 历史名额回报=gate['net'])
            for suffix in EXITS[1:]:
                t = ledgers[model + '_' + suffix].get(day, {})
                row[suffix + '_状态'] = t.get('status', '复核放弃' if code else '空仓')
                row[suffix + '_净损益元'] = t['net_fen'] / 100 if 'net_fen' in t else None
                row[suffix + '_触发'] = t.get('trigger_time')
                row[suffix + '_卖出'] = ';'.join(o['time'] for o in t.get('sales', []))
                row[suffix + '_未卖股数'] = t.get('remaining', 0)
            rows.append(row)
    return rows


def audit(panel, result):
    settings = result['settings']
    budget = settings['capital'] * 100 // settings['count']
    counts = Counter()
    daily, candidates, summaries = [], [], {}
    groups = {}
    for pool in POOLS:
        group = result['groups'][pool]
        samples = panel['groups'][pool]
        index = check_signals(samples, group, budget)
        groups[pool] = index
        for key, account in group['accounts'].items():
            counts.update(check_account(account, key, group['signals'], settings))
            counts['accounts'] += 1
        daily.extend(daily_rows(pool, group, index))
        candidates.extend(candidate_rows(pool, samples[20:], budget))
        summaries[pool] = {}
        for model in MODELS:
            natural, picks = [], []
            for s in group['signals']:
                day = [index[s['date']][c] for c in s['passed'][model]]
                natural.extend(day)
                picks.extend(day[:1])
            base = group['accounts'][model + '_0955_base']
            submitted = sum(bool(t.get('auction', {}).get('requested')) for t in base['trades'])
            funnel = group['funnel'][model]
            assert submitted == funnel['submitted'] <= funnel['approved'] <= len(picks)
            assert funnel['total'] == len(natural) and funnel['chosen'] == len(picks)
            summaries[pool][model] = dict(natural=shape_factors.describe(natural, budget),
                                          chosen=shape_factors.describe(picks, budget))
    assert groups['reference'].keys() == groups['transfer'].keys()
    for day, rows in groups['transfer'].items():
        assert not rows.keys() & groups['reference'][day].keys()
    main = [r.copy() for r in daily if r['股票池'] == POOL_NAMES['transfer'] and r['规则'] == NAMES['rolling']]
    for row, sample in zip(main, panel['groups']['transfer'][paths.WINDOW:], strict=True):
        selection = sample['selection']
        assert row['信号日'] == sample['date']
        row.update(预选数=selection['shortlist'], 涨停剔除数=len(selection['at_upper_1450']),
                   无信号回放数=len(selection['absent']), 基础合格数=selection['inputs'])
        for key, name in FACTORS.items():
            row[name + '数'] = sum(r['shape']['flags'][key] is True for r in sample['records'])
    assert len(main) == len(groups['transfer'])
    return dict(counts=counts, primary=PRIMARY, summaries=summaries), daily, candidates, main


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('universe', 'panel', 'factors', 'study'):
        parser.add_argument(name, type=Path)
    for name in ('daily', 'candidates', 'primary', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    out = (args.daily, args.candidates, args.primary, args.output)
    if not __debug__ or len(set(out)) != len(out) or any(p.exists() for p in out):
        parser.error('请启用断言并使用四个不同的新输出文件')
    panel, result = json.loads(args.panel.read_bytes()), json.loads(args.study.read_bytes())
    assert panel['report_sha256'] == local_factors.digest(args.universe)
    assert result['report_sha256'] == local_factors.digest(args.factors)
    assert result['panel_sha256'] == local_factors.digest(args.panel)
    assert panel['audit']['hypotheses'] == local_factors.digest(PLAN)
    report, daily, candidates, primary = audit(panel, result)
    local_check.write_csv(args.daily, daily)
    local_check.write_csv(args.candidates, candidates)
    local_check.write_csv(args.primary, primary)
    files = [args.universe, args.panel, args.factors, args.study, *out[:3], PLAN,
             Path('tests/test_overnight_shape_transfer.py'), *sorted(Path('scripts/overnight').glob('*.py'))]
    report.update(rows=dict(primary=len(primary), daily=len(daily), candidates=len(candidates)),
                  sha256={str(p): local_factors.digest(p) for p in files})
    local_factors.write(args.output, report)
    print(report['counts'], report['rows'])


if __name__ == '__main__':
    main()
