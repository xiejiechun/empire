"""把信号日 09:35 的涨幅下限分档，固定 14:50 排序和次晨动态卖法。"""
import argparse
import csv
import json
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from . import adaptive_model as timing
from . import joint_model, joint_panel, joint_study, neural_model, threshold_study
from .threshold_model import TARGETS


def freeze(day, levels=TARGETS):
    picks = dict.fromkeys(levels)
    if not day['market']['active']:
        return picks
    ranked = sorted(day['candidates'], key=lambda r: (-Fraction(r['price_fen'], r['reference_fen']), r['code']))
    for level in levels:
        rows = joint_panel.strong(ranked, int(level))
        if rows:
            picks[level] = rows[0]['code']
    return picks


def replay_levels(panel, levels):
    """Use the same rolling sell models for both new periods and prior-study replications."""
    days = panel['days']
    joint_model.validate(days)
    features = [neural_model.signals(d) for d in days]
    records = []
    for start in range(timing.WARMUP, len(days), neural_model.BLOCK):
        begin = max(0, start - timing.WINDOW)
        batch = slice(start, start + neural_model.BLOCK)
        evaluation = days[batch]
        frozen = [freeze(d, levels) for d in evaluation]
        decisions = joint_model.exits(days[begin:start], features[begin:start], evaluation, features[batch])
        for d, picks in zip(evaluation, frozen, strict=True):
            outcomes = {}
            for row in d['candidates']:
                code = row['code']
                item = joint_model.outcome(d, row, decisions)
                item['open_gain'] = row['prices'][0] / row['reference_fen'] - 1
                item['low'] = None
                if item['shares']:
                    held = next(r for r in d['rows'] if r['code'] == code)
                    cross, ref = held['auction']['price'], item['morning']['base_fen']
                    if cross and ref:
                        item['low'] = cross * 100 <= ref * 98
                outcomes[code] = item
            records.append(dict(date=d['date'], due=d['due'], picks=dict(picks, leader=picks['300']), outcomes=outcomes))
    return records


def replay(panel, previous, levels):
    if (len(panel['days']) != len(previous['days']) + timing.WARMUP
            or previous['assumed_limits'] != panel['summary']['assumed_limits']):
        raise ValueError('需要同一时期的联合面板与原始 3% 研究')
    records = replay_levels(panel, levels)
    for d, record, old in zip(panel['days'][timing.WARMUP:], records, previous['days'], strict=True):
        if (old['date'] != d['date'] or old['due'] != d['due'] or old['picks']['leader'] != record['picks']['300']
                or old['market'] != d['market']):
            raise ValueError('3% 原目标或日期不一致')
        if {r['code'] for r in joint_panel.strong(d['candidates'])} != old['outcomes'].keys():
            raise ValueError('原候选集合不一致')
        for code, baseline in old['outcomes'].items():
            item = record['outcomes'][code]
            if any(item[k] != baseline[k] for k in ('sales', 'accepted', 'status', 'shares', 'morning')):
                raise ValueError(f"{d['date']} {code} 原复核、持仓或卖点不一致")
    return records


def analyze(panel, previous):
    floor = panel['summary'].get('opening_floor_bps', 300)
    if floor not in (200, 300):
        raise ValueError('未知的入池起点')
    levels = [k for k in TARGETS if int(k) >= floor]
    days = replay(panel, previous, levels)
    capital = previous['capital']
    stats = {level: threshold_study.buy_result(days, level, capital) for level in levels}
    return dict(capital=capital, budget=previous['budget'], days=days, levels=stats)


def export(report, stream):
    writer = csv.writer(stream)
    writer.writerow(['信号日', '次日', '09:35下限(基点)', '目标', '09:35涨幅', '14:50涨幅', '状态', '股数',
                     '卖出指令', '可执行', '末笔成交', '余股', '净损益(分)', '60秒(分)', '5基点(分)'])
    for day in report['days']:
        for level in report['levels']:
            item = joint_study.chosen(day, level)
            sale = item['sales']['full'] if item and item['shares'] else {}
            signal = None
            if sale:
                node = item['decision']['node']
                signal = item['decision']['path'][-1]['time'] if node is not None else '截止退出'
            writer.writerow([day['date'], day['due'], level, day['picks'][level],
                             item['open_gain'] if item else None, item['gain'] if item else None,
                             item['status'] if item else '空仓', item['shares'] if item else 0,
                             signal, sale.get('ready'), sale.get('last'), sale.get('remaining', 0),
                             *(joint_study.net(day, level, k) for k in ('full', 'slow', 'slip'))])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('previous', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--csv', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error('请分别指定新的报告和明细文件')
    panel, prior = args.panel.read_bytes(), args.previous.read_bytes()
    data, previous = json.loads(panel), json.loads(prior)
    if data['summary'].get('opening_floor_bps', 300) == 300 and sha256(panel).hexdigest() != previous['panel_sha256']:
        parser.error('3% 原面板与历史回放不匹配')
    report = analyze(data, previous)
    report.update(panel_sha256=sha256(panel).hexdigest(), previous_sha256=sha256(prior).hexdigest())
    content = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    with args.csv.open('x', encoding='utf-8-sig', newline='') as stream:
        export(report, stream)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(len(report['days']), '交易日')


if __name__ == '__main__':
    main()
