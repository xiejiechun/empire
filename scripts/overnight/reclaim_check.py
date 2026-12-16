"""逐日复核筛选和成交，导出手动目标、全部自然名单及次日未触及案例。"""
import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import fmean

from . import (
    local_check,
    local_factors,
    local_shapes,
    multiday,
    paths,
    reclaim,
    reclaim_factors,
    shape_check,
)
from .reclaim_panel import PLAN, POOLS

LABELS = dict(extension='361至600', transfer='121至360', reference='前120')
RULES = dict(fade='早盘回落', half='收复一半', flow='收复且上涨段量占优',
             below='再加增量与前高约束', rolling='再加历史验证', timed='同日回落组对照')


def candidate_rows(pool, sample, budget):
    for r in sample['records']:
        feature = r['reclaim']
        values = r['shape']['values']
        item = dict(股票池=LABELS[pool], 信号日=sample['date'], 次日=sample['due'], 代码=r['code'],
                    前收分=r['reference_fen'], 早盘五分钟最高分=feature['high'], 午间价分=feature['midday'],
                    信号价分=r['price_fen'], 涨停价分=r['upper_fen'], 涨幅=r['gain'],
                    收复比例=feature['recovered'], 上涨段量占比=feature['up_fraction'],
                    午后量股=values['pm_shares'], 午后五日同钟中位股=values['pm_shares5'],
                    近5日位置=values['position5'], 近10日位置=values['position10'], 近20日位置=values['position20'],
                    此前20日中位股=r['typical_shares'], 近三日涨幅=values['change3'],
                    前三日比此前五日均量=values['volume_ratio'], 五日同钟量比=values['same_clock_volume'],
                    尾盘二十分钟量比=values['late_ratio'], **feature['flags'])
        item.update({shape_check.FACTORS[k]: r['shape']['flags'][k] for k in local_shapes.FACTORS})
        item.update(主规则过关=reclaim.flow(r), 复核=r['check']['reason'], 名额状态=r['status'],
                    名额回报=paths.slot_return(r, budget), 净损益分=r['net_fen'], 未清股数=r['remaining'],
                    次日开盘停牌=r['halted_open'], 无回放=r['missing_replay'], 次日参考前收分=r['next_reference_fen'],
                    日线开盘分=r['open_fen'], 十分钟完整=r['complete'], 首触3时刻=r['first_hit_time'],
                    峰值分=r['peak_fen'], 峰值时刻=r['peak_time'])
        item.update({f'触及{n}%': multiday.outcome(r, n) for n in (1, 2, 3, 5)})
        for i, (price, size) in enumerate(zip(r['morning_fen'], r['morning_shares'], strict=True), 1):
            item[f'第{i}段末价分'] = price
            item[f'第{i}段量股'] = size
        yield item


def daily_rows(pool, group, samples, budget):
    ledgers = {k: {t['date']: t for t in a['trades']} for k, a in group['accounts'].items()}
    for i, (signal, sample) in enumerate(zip(group['signals'], samples, strict=True)):
        day = signal['date']
        lookup = {r['code']: r for r in sample['records']}
        gate = signal['enabled']
        for model in reclaim.MODELS:
            codes = signal['passed'][model]
            targets = [lookup[c]['hit'] for c in codes]
            slots = [paths.slot_return(lookup[c], budget) for c in codes]
            code = codes[0] if codes else None
            source = lookup.get(code, {})
            name = model + '_0955_base'
            trade = ledgers[name].get(day, {})
            check = signal['checks'].get(code, {})
            auction, buy = trade.get('auction', {}), trade.get('buy') or {}
            point = group['accounts'][name]['equity'][i]
            feature = source.get('reclaim', {})
            row = dict(股票池=LABELS[pool], 规则=RULES[model], 信号日=day, 结算日=signal['due'],
                       可比数=sample['comparable'], 早盘回落数=len(lookup),
                       自然过关数=len(codes), 全部过关代码=';'.join(codes), 自然触及3数=targets.count(True),
                       自然未知数=targets.count(None), 名额未知数=slots.count(None),
                       当日等权名额回报=fmean(slots) if slots and None not in slots else None,
                       第一名固定名额回报=slots[0] if slots else None,
                       唯一目标=code, 信号价分=source.get('price_fen'),
                       收复比例=feature.get('recovered'), 上涨段量占比=feature.get('up_fraction'),
                       复核=check.get('reason'), 指示时刻=check.get('time'), 指示价分=check.get('indicative_fen'),
                       限价分=auction.get('limit_fen'), 申报股数=auction.get('requested', 0),
                       竞价增量股=auction.get('cross_volume'), 竞价成交价分=auction.get('cross_fen'),
                       买入股数=buy.get('shares', 0),
                       买入价分=auction.get('cross_fen') if buy else None,
                       次日参考前收分=source.get('next_reference_fen'), 次日开盘分=source.get('open_fen'),
                       次日触及3=source.get('hit'), 首触3时刻=source.get('first_hit_time'),
                       峰值分=source.get('peak_fen'), 峰值时刻=source.get('peak_time'),
                       结算权益元=point['equity_fen'] / 100, 训练起=signal['training_start'],
                       训练止=signal['training_end'], 历史门槛通过=gate['active'], 历史已知数=gate['n'],
                       历史天数=gate['days'], 历史触及率=gate['rate'], 历史回落组触及率=gate['baseline'],
                       历史日均名额回报=gate['net'])
            for suffix in reclaim.EXITS:
                t = ledgers[model + '_' + suffix].get(day, {})
                row[suffix + '_状态'] = t.get('status', '复核放弃' if code else '空仓')
                row[suffix + '_净损益元'] = t['net_fen'] / 100 if 'net_fen' in t else None
                row[suffix + '_未卖股数'] = t.get('remaining', 0)
                row[suffix + '_卖出时刻'] = ';'.join(o['time'] for o in t.get('sales', []))
                row[suffix + '_卖出分及股数'] = ';'.join(
                    f'{p}×{n}' for sale in t.get('sales', []) for p, n in sale['levels_fen'])
                if suffix.startswith(('bid3', '0935')):
                    shadow = t.get('fixed_0955', {})
                    row[suffix + '_同股数0955净损益元'] = shadow['net_fen'] / 100 if 'net_fen' in shadow else None
                if suffix.startswith('bid3'):
                    row[suffix + '_买一触发'] = t.get('trigger_time')
                    row[suffix + '_触发价分'] = t.get('trigger_bid_fen')
            yield row


def weighting(days):
    """Post-hoc accounting for unequal daily counts, using the same fixed budget in every slot."""
    active = [d for d in days if d['自然过关数']]
    counts = [d['自然过关数'] for d in active]
    unknown = sum(d['名额未知数'] for d in active)
    result = dict(days=len(active), stocks=sum(counts), unknown=unknown)
    if not active or unknown:
        return result
    means = [d['当日等权名额回报'] for d in active]
    first = [d['第一名固定名额回报'] for d in active]
    totals = [v * n for v, n in zip(means, counts, strict=True)]
    best = totals.index(max(totals))
    remaining = sum(counts) - counts[best]
    result.update(per_stock=fmean(means, weights=counts), per_day=fmean(means), leader=fmean(first),
                  largest_contribution=active[best]['信号日'], contribution=totals[best],
                  without_largest=(sum(totals) - totals[best]) / remaining if remaining else None)
    return result


def attribution(group, model, rows):
    orders = group['accounts'][model + '_0955_base']['trades']
    summary = {}
    for name, expected in (('hit', True), ('miss', False), ('unknown', None)):
        trades = [t for t in orders if t['buy'] and rows[t['date'], t['code']]['hit'] is expected]
        profits = [t['net_fen'] for t in trades if 'net_fen' in t]
        summary[name] = dict(bought=len(trades), closed=len(profits), wins=sum(v > 0 for v in profits),
                             closed_fen=sum(profits))
    return summary


def verify_signal(actual, expected, lookup):
    for key in ('date', 'due', 'training_start', 'training_end', 'training_due', 'passed', 'frozen', 'enabled'):
        assert actual[key] == expected[key]
    assert actual['training_end'] < actual['training_due'] == actual['date']
    day = actual['date']
    for model in reclaim.MODELS:
        codes = actual['passed'][model]
        assert [r['code'] for r in actual['frozen'][model]] == codes[:1]
        assert [r['code'] for r in actual['picks'][model]] == [
            c for c in codes[:1] if lookup[day, c]['check']['accepted']]
        if codes:
            c = codes[0]
            row = lookup[day, c]
            assert row['check'] == actual['checks'][c]
            assert all(row[k] == v for k, v in actual['next_observations'][c].items())
    assert bool(actual['passed']['timed']) == bool(actual['passed']['flow'])
    assert set(actual['passed']['flow']) == {
        c for c in actual['passed']['fade'] if reclaim.flow(lookup[day, c])}


def audit(panel, result):
    reclaim_factors.prepare(panel)
    settings = result['settings']
    budget = settings['capital'] * 100 // settings['count']
    daily, candidates, counts, summaries = [], [], Counter(), {}
    seen = set()
    for pool in POOLS:
        group, samples = result['groups'][pool], panel['groups'][pool]
        predictions = samples[paths.WINDOW:]
        lookup = {(s['date'], r['code']): r for s in predictions for r in s['records']}
        assert not seen.intersection(lookup)
        seen.update(lookup)
        for actual, expected in zip(group['signals'], reclaim.walk(samples, budget), strict=True):
            verify_signal(actual, expected, lookup)
        for key, account in group['accounts'].items():
            counts.update(shape_check.check_account(account, key, group['signals'], settings))
            counts['accounts'] += 1
            for t in account['trades']:
                if 'trigger_time' in t:
                    assert '09:30:00' <= t['trigger_time'] < '09:40:00'
                    assert t['trigger_bid_fen'] * 100 >= t['trigger_ref_fen'] * 103
                elif '_bid3_' in key and t['buy']:
                    assert t['status'] == t['fixed_0955']['status']
                    assert t.get('net_fen') == t['fixed_0955'].get('net_fen')
        summaries[pool] = {}
        for m in reclaim.MODELS:
            natural = [lookup[s['date'], c] for s in group['signals'] for c in s['passed'][m]]
            picks = [lookup[s['date'], c] for s in group['signals'] for c in s['passed'][m][:1]]
            totals = group['funnel'][m]
            assert totals['total'] == len(natural) and totals['chosen'] == len(picks)
            summaries[pool][m] = dict(natural=reclaim_factors.describe(natural, budget),
                                      picks=reclaim_factors.describe(picks, budget),
                                      realized=attribution(group, m, lookup))
        detail = list(daily_rows(pool, group, predictions, budget))
        flow = [d for d in detail if d['规则'] == RULES['flow']]
        summaries[pool]['flow']['exploratory_weighting'] = dict(
            full=weighting(flow), single=weighting([d for d in flow if d['自然过关数'] == 1]),
            multiple=weighting([d for d in flow if d['自然过关数'] > 1]),
            early=weighting([d for d in flow if d['信号日'] < result['split']]),
            later=weighting([d for d in flow if d['信号日'] >= result['split']]))
        daily.extend(detail)
        for s in predictions:
            candidates.extend(candidate_rows(pool, s, budget))
    main = [row for row in daily if row['股票池'] == LABELS['extension'] and row['规则'] == RULES['flow']]
    assert len(main) == len(result['groups']['extension']['signals'])
    return dict(counts=counts, summaries=summaries), daily, candidates, main


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('panel', 'factors', 'study'):
        parser.add_argument(name, type=Path)
    for name in ('daily', 'candidates', 'primary', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    out = (args.daily, args.candidates, args.primary, args.output)
    if not __debug__ or len(set(out)) != len(out) or any(p.exists() for p in out):
        parser.error('需启用断言并使用四个不同的新输出文件')
    panel, result = json.loads(args.panel.read_bytes()), json.loads(args.study.read_bytes())
    assert result['report_sha256'] == local_factors.digest(args.factors)
    assert result['panel_sha256'] == local_factors.digest(args.panel)
    assert panel['audit']['hypotheses'] == local_factors.digest(PLAN)
    report, daily, candidates, primary = audit(panel, result)
    local_check.write_csv(args.daily, daily)
    local_check.write_csv(args.candidates, candidates)
    local_check.write_csv(args.primary, primary)
    files = [args.panel, args.factors, args.study, *out[:3], PLAN, Path('tests/test_overnight_reclaim.py'),
             *sorted(Path('scripts/overnight').glob('reclaim*.py'))]
    report.update(rows=dict(primary=len(primary), daily=len(daily), candidates=len(candidates)),
                  sha256={str(p): local_factors.digest(p) for p in files})
    local_factors.write(args.output, report)
    print(report['counts'], report['rows'])


if __name__ == '__main__':
    main()
