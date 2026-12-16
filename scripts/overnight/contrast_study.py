"""从次晨触及 3% 反查同日形态，再按滚动配对模型重放买卖。"""
import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from statistics import fmean

import numpy as np

from . import contrast_exits, joint_diagnostics, joint_study, setup_study
from . import contrast_model as model


def match_details(rows, values, training, *, only=None):
    coefficients = np.array([training['weights'][k] for k in model.NAMES])
    result = []
    for a, b, gap in model.matches(rows, only=only):
        score = float((model.vector(values[a]) - model.vector(values[b])) @ coefficients)
        diff = {k: values[a][k] - values[b][k] for k in model.NAMES}
        result.append(dict(hit=a, miss=b, gap=gap, advantage=score, diff=diff))
    return result


def assess(day, source, values, picks, scores, training):
    rows, outcomes = day['candidates'], source['outcomes']
    if (source['date'] != day['date'] or source['due'] != day['due'] or source['market'] != day['market']
            or picks['leader'] != source['picks']['leader'] or set(values) != outcomes.keys()):
        raise ValueError('信号日期、原目标或候选错位')
    for row in rows:
        item = outcomes[row['code']]
        if any(item[k] != row[k] for k in ('price_fen', 'reference_fen', 'code', 'morning')):
            raise ValueError('成交研究与原始候选不符')
    active = day['market']['active']
    pairs = match_details(rows, values, training) if active else []
    leader = outcomes.get(picks['leader'])
    bought_hit = bool(leader and leader['shares'] and leader['morning']['hit'])
    held = match_details(rows, values, training, only=leader['code']) if bought_hit else []
    return dict(date=day['date'], due=day['due'], training=training, market=day['market'],
                picks=picks, scores=scores, values=values, outcomes=outcomes, pairs=pairs, held=held,
                bought_hit=bought_hit, timing=contrast_exits.simulate(day, source),
                volume_pairs=contrast_exits.wait_effect(day, outcomes))


def day_intervals(matrix):
    """Keep empty sessions on the calendar when resampling date means."""
    n, width = matrix.shape
    known = np.isfinite(matrix[:, 0])
    if n < setup_study.BLOCK or known.sum() < 2:
        return [[None, None] for _ in range(width)]
    rng = np.random.default_rng(20261216)
    blocks = (n + setup_study.BLOCK - 1) // setup_study.BLOCK
    start = rng.integers(n, size=(setup_study.DRAWS, blocks))
    index = (start[:, :, None] + np.arange(setup_study.BLOCK)).reshape(len(start), -1)[:, :n] % n
    count = known[index].sum(axis=1)
    valid = count > 0
    totals = np.nan_to_num(matrix)[index[valid]].sum(axis=1)
    return np.quantile(totals / count[valid, None], [.025, .975], axis=0).T.tolist()


def describe(days, key):
    pairs = [p for d in days for p in d[key]]
    result = dict(count=len(pairs), sessions=sum(bool(d[key]) for d in days),
                  higher=sum(p['advantage'] > 0 for p in pairs), tied=sum(p['advantage'] == 0 for p in pairs))
    if not pairs:
        return result
    matrix = np.full((len(days), len(model.NAMES)), np.nan)
    for i, day in enumerate(days):
        if day[key]:
            matrix[i] = [fmean(p['diff'][k] for p in day[key]) for k in model.NAMES]
    intervals = day_intervals(matrix)
    result['features'] = {k: dict(mean=float(np.nanmean(matrix[:, i])), interval=intervals[i],
                                  positive=int((matrix[:, i] > 0).sum()))
                          for i, k in enumerate(model.NAMES)}
    result['mean_gap'] = fmean(p['gap'] for p in pairs)
    result['opening'] = {side: joint_diagnostics.opening([d['outcomes'][p[side]] for d in days for p in d[key]])
                         for side in ('hit', 'miss')}
    return result


def comparisons(days, key, capital):
    all_days = joint_study.compare(days, key, 'leader', capital)
    known = [d for d in days if d['date'] not in all_days['missing']]
    same = joint_study.compare(known, key, 'leader', capital)
    curves = {k: joint_study.metrics(known, k, 'full', capital) for k in ('leader', key)}
    return dict(all_days=all_days, known=same, known_stats=curves)


def wait_stats(days):
    matrix = np.full((len(days), 3), np.nan)
    total = known = 0
    for i, d in enumerate(days):
        pairs = d['volume_pairs']
        valid = [p for p in pairs if p['high_wait'] is not None and p['low_wait'] is not None]
        total += len(pairs)
        known += len(valid)
        if valid:
            high = fmean(p['high_wait'] for p in valid)
            low = fmean(p['low_wait'] for p in valid)
            matrix[i] = high, low, high - low
    sessions = int(np.isfinite(matrix[:, 0]).sum())
    result = dict(pairs=total, known=known, sessions=sessions)
    if known:
        for i, interval in enumerate(day_intervals(matrix)):
            name = ('high', 'low', 'difference')[i]
            result[name] = dict(mean=float(np.nanmean(matrix[:, i])), interval=interval,
                                positive=int((matrix[:, i] > 0).sum()))
    return result


def gap_summary(days):
    """Mark settled leader positions at the opening cross without assuming a fill there."""
    groups = {'hit': [], 'miss': [], 'unknown': []}
    for d in days:
        row = joint_study.chosen(d, 'leader')
        if not row or not row['shares']:
            continue
        cross = d['timing'][row['code']]['auction']['price']
        net = row['sales']['full']['net_fen']
        hit = row['morning']['hit']
        group = 'unknown' if hit is None else ('hit' if hit else 'miss')
        gap = cross * row['shares'] - row['buy']['value_fen'] if cross else None
        groups[group].append((net, gap))
    result = {}
    for group, trades in groups.items():
        matched = [(net, gap) for net, gap in trades if net is not None and gap is not None]
        result[group] = dict(positions=len(trades), known=len(matched), wins=sum(n > 0 for n, _ in matched),
                             down=sum(g < 0 for _, g in matched), gap_fen=sum(g for _, g in matched),
                             after_fen=sum(n - g for n, g in matched), net_fen=sum(n for n, _ in matched))
    return result


def analyze(panel, study):
    aligned = zip(model.walk(panel['days']), study['days'], strict=True)
    days = [assess(day, source, values, picks, scores, training)
            for (day, values, picks, scores, training), source in aligned]
    capital = study['capital']
    rows = [v for d in days if d['market']['active'] for v in d['outcomes'].values()]
    stats = {k: {rule: joint_study.metrics(days, k, rule, capital) for rule in joint_study.EXITS}
             for k in model.RULES}
    coverage = dict(days=len(days), first=days[0]['date'], last=days[-1]['date'], candidates=len(rows),
                    missing_opening=sum(v['morning'].get('missing_auction') is True for v in rows),
                    unknown=sum(v['morning']['hit'] is None for v in rows),
                    hits=sum(v['morning']['hit'] is True for v in rows),
                    bought_hits=sum(d['bought_hit'] for d in days),
                    alternatives=sum(len(d['scores']) > 1 for d in days))
    return dict(capital=capital, budget=study['budget'], assumed_limits=study['assumed_limits'],
                coverage=coverage, pairs=describe(days, 'pairs'), held=describe(days, 'held'),
                stats=stats, mornings={k: joint_study.opening(days, k) for k in model.RULES},
                comparisons={k: comparisons(days, k, capital) for k in ('contrast', 'up')},
                exits=contrast_exits.analyze(days, capital), waiting=wait_stats(days),
                opening_split=gap_summary(days), days=days)


def exit_columns(trace, row):
    if not trace:
        return [None] * (2 + 2 * len(contrast_exits.RULES))
    values = [trace['auction']['price'], trace['armed']]
    for rule in contrast_exits.RULES:
        sale = trace['variants'].get(rule, row['sales'])['full']
        values.extend((sale['ready'], sale['net_fen']))
    return values


def export(report, stream):
    writer = csv.writer(stream)
    header = ['信号日', '退出日', '市场允许', '历史配对数', '原目标', '配对模型目标', '上涨量目标',
              '证券', '14:50涨幅', '可换组得分', '首段量占比', '上涨段量占比', '午后量占比', '尾盘量占比',
              '午后涨幅', '峰值回落', '7%点占比', '相对量', '前五日涨幅', '近期相对量', '突破幅度',
              '次晨触及3%', '全体配对另一方', '持仓配对另一方', '复核通过', '委托状态', '股数',
              '卖出信号', '最晚成交', '余股', '净损益(分)', '截止退出(分)', '60秒(分)', '5基点(分)',
              '次晨参考前收(分)', '09:35前价(分)', '09:40前价(分)', '首段股数', '次段股数',
              '次晨竞价成交价(分)', '买一首次达标', '直接卖可执行', '直接卖(分)', '回落卖可执行',
              '回落卖(分)', '双模型确认可执行', '双模型确认(分)', '首段量分组', '首段量配对另一方',
              '09:36卖净损益(分)', '等到09:54相对收益', '买入成交金额(分)']
    writer.writerow(header)
    for d in report['days']:
        prefix = [d['date'], d['due'], d['market']['active'], d['training']['pairs'],
                  *(d['picks'][k] for k in model.RULES)]
        if not d['outcomes']:
            writer.writerow(prefix + [None] * (len(header) - len(prefix)))
        partners = {}
        for key in ('pairs', 'held'):
            partners[key] = {}
            for p in d[key]:
                partners[key].update({p['hit']: p['miss'], p['miss']: p['hit']})
        volume = {}
        for p in d['volume_pairs']:
            for side, other in (('high', 'low'), ('low', 'high')):
                volume[p[side]] = [side, p[other], p[side + '_early']['net_fen'], p[side + '_wait']]
        for code, row in d['outcomes'].items():
            morning, shares = row['morning'], row['shares']
            signal, sale = None, {}
            if shares:
                decision = row['decision']
                signal = decision['path'][-1]['time'] if decision['node'] else '截止退出'
                sale = row['sales']['full']
            writer.writerow([*prefix, code, row['gain'], d['scores'].get(code),
                             *(d['values'][code][k] for k in model.NAMES), morning['hit'],
                             partners['pairs'].get(code), partners['held'].get(code), row['accepted'],
                             row['status'], shares, signal, sale.get('last'), sale.get('remaining', 0),
                             *(row['sales'][k]['net_fen'] if shares else 0 for k in joint_study.EXITS[:4]),
                             morning['base_fen'], *morning['morning_fen'][:2], *morning['morning_shares'][:2],
                             *exit_columns(d['timing'].get(code), row), *volume.get(code, [None] * 4),
                             row['buy']['value_fen'] if shares else None])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('study', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--csv', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error('请分别指定新的报告和明细文件')
    data, results = args.panel.read_bytes(), args.study.read_bytes()
    study = json.loads(results)
    if sha256(data).hexdigest() != study['panel_sha256']:
        parser.error('原始面板与成交研究摘要不匹配')
    report = analyze(json.loads(data), study)
    report.update(study_sha256=sha256(results).hexdigest(), panel_sha256=study['panel_sha256'])
    content = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    with args.csv.open('x', encoding='utf-8-sig', newline='') as stream:
        export(report, stream)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(report['coverage'])


if __name__ == '__main__':
    main()
