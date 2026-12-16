"""Offline audit and full daily/negative-case exports of the local-shape study."""
import argparse
import csv
import json
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import local_factors, local_study, multiday, paths


def rounded(value, rate):
    return int((Decimal(value) * Decimal(str(rate))).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def audit(factors, result):
    expected = local_study.walk(factors['samples'], factors['settings']['capital'] * 100 // factors['settings']['count'])
    lookup = {(s['date'], r['code']): r for s in factors['samples'] for r in s['records']}
    for before, after in zip(expected, result['signals'], strict=True):
        for key in ('date', 'due', 'frozen', 'passed', 'enabled', 'training_start', 'training_end', 'training_due'):
            assert before[key] == after[key], (after['date'], key)
        assert before['training_due'] <= before['date']
        chosen = {r['code'] for rows in after['frozen'].values() for r in rows}
        for code in chosen:
            row, obs = lookup[after['date'], code], after['next_observations'][code]
            assert obs['peak_fen'] == row['peak_fen']
            assert obs['complete'] == row['complete']
            assert bool(obs['first_hit_time']) == (multiday.outcome(row, 3) is True)
    counts = Counter()
    for key, account in result['accounts'].items():
        cash = factors['settings']['capital'] * 100
        model = key.rsplit('_', 2)[0]
        expected_dates = {s['date'] for s in result['signals'] if s['picks'][model]}
        assert {t['date'] for t in account['trades']} == expected_dates
        by_date = {t['date']: t for t in account['trades']}
        by_due = {t['due']: t for t in account['trades']}
        settings = result['settings']
        slip = Decimal(settings['slippage_bps']) + (3 if key.endswith('_slip') else 0)
        for trade in account['trades']:
            counts['orders'] += 1
            if not trade['buy']:
                continue
            buy = trade['buy']
            counts['bought'] += 1
            assert buy['shares'] - sum(s['shares'] for s in trade['sales']) == trade['remaining']
            assert buy['shares'] <= trade['auction']['requested']
            assert buy['shares'] <= trade['auction']['cross_volume'] // 100
            assert all(p < trade['auction']['limit_fen'] for p, _ in buy['levels_fen'])
            for sell, order in [(False, buy), *((True, s) for s in trade['sales'])]:
                counts['fills'] += 1
                assert order['shares'] == sum(n for _, n in order['levels_fen'])
                value = sum(p * n for p, n in order['levels_fen'])
                assert value == order['value_fen']
                costs = dict(commission=max(500, rounded(value, Decimal(settings['commission_bps']) / 10000)),
                             transfer=rounded(value, '.00001'), stamp=rounded(value, '.0005') if sell else 0,
                             slippage=rounded(value, slip / 10000))
                assert costs == order['fees_fen'], (key, trade['date'], costs)
                assert order['cash_delta_fen'] == (value if sell else -value) - sum(costs.values())
                assert '09:30:00' <= order['time'] < '10:00:00' if sell else order['time'] >= '15:00:00'
            if not trade['remaining']:
                assert trade['net_fen'] == buy['cash_delta_fen'] + sum(s['cash_delta_fen'] for s in trade['sales']) + trade['dividend_fen']
        # Check every cash ledger point without using the shared summary implementation.
        for signal, point in zip(result['signals'], account['equity'], strict=True):
            yesterday = by_due.get(signal['date'])
            if yesterday and yesterday['buy']:
                cash += sum(s['cash_delta_fen'] for s in yesterday['sales'])
            purchase = by_date.get(signal['date'])
            if purchase and purchase['buy']:
                cash += purchase['buy']['cash_delta_fen']
            today = by_due.get(signal['due'])
            if today and today['buy']:
                cash += sum(s['cash_delta_fen'] for s in today['sales'])
            assert point['date'] == signal['due']
            assert point['cash_fen'] == cash, (key, signal['date'], cash, point['cash_fen'])
            assert point['equity_fen'] == point['cash_fen'] + point['marked_fen'] + point['receivable_fen']
            # Next iteration already starts after today's morning; its sale was included above.
            if today and today['buy']:
                by_due.pop(signal['due'])
        final = account['equity'][-1]['equity_fen']
        assert account['summary']['net_fen'] == final - settings['capital'] * 100
    return dict(counts, days=len(expected), accounts=len(result['accounts']), signal_audit='pass',
                execution_cash_fees_audit='pass')


def write_csv(path, rows):
    with Path(path).open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def export_daily(result, path):
    rows = []
    for signal in result['signals']:
        for model in local_study.MODELS:
            pick = next(iter(signal['frozen'][model]), {})
            code = pick.get('code')
            row = dict(信号日=signal['date'], 结算日=signal['due'], 规则=model,
                       可比股票数=signal['complete'], 自然过关数=len(signal['passed'][model]),
                       全部过关代码=';'.join(signal['passed'][model]), 唯一目标=code or '',
                       复核=signal['checks'].get(code, {}).get('reason', ''),
                       获准申报=bool(signal['picks'][model]),
                       历史起点=signal['training_start'], 历史终点=signal['training_end'])
            for suffix in ('0955_base', '0955_slip', 'confirmed_base', 'confirmed_slow'):
                account = result['accounts'][model + '_' + suffix]
                trade = next((t for t in account['trades'] if t['date'] == signal['date']), {})
                row.update({suffix + '_状态': trade.get('status', '无目标' if not code else '复核放弃'),
                            suffix + '_买入股数': trade['buy']['shares'] if trade.get('buy') else 0,
                            suffix + '_未卖股数': trade.get('remaining', 0),
                            suffix + '_净收益元': trade['net_fen'] / 100 if 'net_fen' in trade else '',
                            suffix + '_卖出时刻': ';'.join(s['time'] for s in trade.get('sales', []))})
            obs = signal.get('next_observations', {}).get(code, {})
            row.update(次日首触3时刻=obs.get('first_hit_time') or '',
                       次日十分钟峰值时刻=obs.get('peak_time') or '',
                       次日十分钟完整=obs.get('complete', ''))
            rows.append(row)
    write_csv(path, rows)


def export_candidates(factors, path):
    rows = []
    budget = factors['settings']['capital'] * 100 // factors['settings']['count']
    for sample in factors['samples'][20:]:
        for r in sample['records']:
            row = dict(信号日=sample['date'], 结算日=sample['due'], 代码=r['code'],
                       涨幅1450=r['gain'], 价1450分=r['price_fen'],
                       **r['shape']['flags'], **r['shape']['values'])
            row.update({f'次日触及{n}': multiday.outcome(r, n) for n in (1, 2, 3, 5)})
            row.update(独立名额状态=r['status'], 独立名额净收益=paths.slot_return(r, budget),
                       独立名额未清股数=r['remaining'], 次日首价分=r['first_fen'])
            row.update({f'次日第{i+1}段末价分': v for i, v in enumerate(r['morning_fen'])})
            row.update({f'次日第{i+1}段量股': v for i, v in enumerate(r['morning_shares'])})
            rows.append(row)
    write_csv(path, rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('factors', type=Path)
    parser.add_argument('result', type=Path)
    parser.add_argument('--daily', type=Path, required=True)
    parser.add_argument('--candidates', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if any(p.exists() for p in (args.daily, args.candidates, args.output)):
        parser.error('输出已存在')
    factors, result = [json.loads(p.read_text(encoding='utf8')) for p in (args.factors, args.result)]
    assert local_factors.digest(args.factors) == result['report_sha256']
    checks = audit(factors, result)
    export_daily(result, args.daily)
    export_candidates(factors, args.candidates)
    files = [args.factors, args.result, args.daily, args.candidates,
             Path('docs/overnight-local-shapes.md'), *Path('scripts/overnight').glob('local_*.py'),
             Path('tests/test_overnight_local_shapes.py')]
    checks['sha256'] = {str(p): local_factors.digest(p) for p in files}
    local_factors.write(args.output, checks)
    print(checks)


if __name__ == '__main__':
    main()
