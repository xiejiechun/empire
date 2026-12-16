"""同时检验多档开盘冲高的预测、收益、低开过滤和提前卖出。"""
import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from . import contrast_model, forward_study, joint_study, neural_study
from . import threshold_exits as exits
from . import threshold_model as model


def walk(panel, tape, study):
    if study['assumed_limits'] != panel['summary']['assumed_limits']:
        raise ValueError('限价设置不一致')
    history = []
    days = []
    for loaded, source in zip(model.walk(panel, tape), study['days'], strict=True):
        day, observed, picks, scores, training = loaded
        outcomes = source['outcomes']
        if (day['date'] != source['date'] or day['due'] != source['due'] or day['market'] != source['market']
                or picks['leader'] != source['picks']['leader'] or scores.keys() != outcomes.keys()):
            raise ValueError('原回放与多档目标错位')
        changes = exits.variants(day, source, observed)
        rolling = exits.choose(history, day, changes, outcomes.get(picks['leader']))
        rows = {}
        for r in day['candidates']:
            code = r['code']
            obs, item = observed[code], outcomes[code]
            if obs['hit']['300'] != item['morning']['hit'] or item['morning'] != r['morning']:
                raise ValueError('原成交触及结果不一致')
            rows[code] = dict(item, scores=scores[code], features=contrast_model.features(r),
                              hit=obs['hit'], low=obs['low'], first=obs['first'], cross=obs['auction']['price'])
        days.append(dict(date=day['date'], due=day['due'], market=day['market'], training=training, picks=picks,
                         outcomes=rows, rolling=rolling, changes=changes))
    return days


def matched(days, level):
    features = []
    correct, count = 0., 0
    for day in days:
        if not day['market']['active']:
            continue
        rows = day['outcomes']
        hit = [r for r in rows.values() if r['hit'][level] is True]
        miss = [r for r in rows.values() if r['hit'][level] is False]
        pairs = list(forward_study.matched_pairs(hit, miss))
        if not pairs:
            continue
        for a, b, _ in pairs:
            diff = rows[a]['scores'][level] - rows[b]['scores'][level]
            correct += (diff > 0) + .5 * (diff == 0)
        count += len(pairs)
        features.append({k: fmean(rows[a]['features'][k] - rows[b]['features'][k] for a, b, _ in pairs)
                         for k in contrast_model.NAMES})
    return dict(count=count, dates=len(features), accuracy=correct / count if count else None,
                differences={k: neural_study.mean([v[k] for v in features]) for k in contrast_model.NAMES})


def threshold_counts(days, key, level):
    picks = [v for d in days if (v := joint_study.chosen(d, key))]
    holdings = [v for v in picks if v['shares']]
    closed = [v for v in holdings if not v['sales']['full']['remaining']]
    hits = [v for v in closed if v['hit'][level] is True]
    return dict(targets=len(picks), known=sum(v['hit'][level] is not None for v in picks),
                hits=sum(v['hit'][level] is True for v in picks), bought=len(holdings), closed=len(closed),
                closed_known=sum(v['hit'][level] is not None for v in closed), closed_hits=len(hits),
                bid_hits=sum(level in v['first'] for v in closed),
                wins=sum(v['sales']['full']['net_fen'] > 0 for v in hits),
                retained=sum(v['sales']['full']['net_fen'] * 10000 >= int(level) * v['buy']['value_fen'] for v in hits),
                realized=sum(v['sales']['full']['net_fen'] for v in hits))


def buy_result(days, key, capital):
    picks = [v for d in days if (v := joint_study.chosen(d, key))]
    holdings = [v for v in picks if v['shares']]
    result = dict(stats={k: joint_study.metrics(days, key, k, capital) for k in exits.COSTS},
                  low=sum(v['low'] is True for v in holdings), low_known=sum(v['low'] is not None for v in holdings))
    if key != 'leader':
        comparison = joint_study.compare(days, key, 'leader', capital)
        result['comparison'] = comparison
        if comparison['missing']:
            known = [d for d in days if d['date'] not in comparison['missing']]
            result['common'] = joint_study.compare(known, key, 'leader', capital)
    return result


def analyze(panel, tape, study):
    days = walk(panel, tape, study)
    capital = study['capital']
    active = [v for d in days if d['market']['active'] for v in d['outcomes'].values()]
    buy = {k: buy_result(days, k, capital) for k in model.BUY}
    risk = [(v['scores']['low'], v['low']) for v in active if v['low'] is not None]
    levels = {}
    for k in model.TARGETS:
        known = [(v['scores'][k], v['hit'][k]) for v in active if v['hit'][k] is not None]
        levels[k] = dict(known=len(known), hits=sum(y for _, y in known), auc=neural_study.auc(known),
                         matched=matched(days, k), leader=threshold_counts(days, 'leader', k),
                         single=threshold_counts(days, k, k))
    policies = [p + k for p in exits.POLICIES for k in model.TARGETS]
    sell = {key: exits.compare(days, key, capital) for key in (*policies, 'rolling')}
    return dict(capital=capital, budget=study['budget'], assumed_limits=study['assumed_limits'],
                first=days[0]['date'], last=days[-1]['date'], candidates=len(active), risk_known=len(risk),
                low=sum(y for _, y in risk), risk_auc=neural_study.auc(risk),
                buy=buy, levels=levels, sell=sell, days=days)


def export(report, stream):
    writer = csv.writer(stream)
    writer.writerow(['信号日', '次日', '档位(基点)', '涨幅第一', '原股数', '原净损益(分)', '成交触及',
                     '首次买一达标', '逐帧卖可执行', '逐帧卖末笔', '逐帧卖余股', '逐帧卖净损益(分)',
                     '回落确认净损益(分)', '同档预测目标', '预测目标触及', '预测目标股数', '预测目标净损益(分)',
                     '均分目标', '均分净损益(分)', '扣风险目标', '扣风险净损益(分)', '过滤后目标', '过滤净损益(分)',
                     '历史选择档位(基点)', '历史选择净损益(分)', '原目标次晨低开至少2%', '原目标预测风险分',
                     '逐帧卖60秒(分)', '逐帧卖5基点(分)'])
    for day in report['days']:
        v = joint_study.chosen(day, 'leader')
        base = v['sales']['full'] if v and v['shares'] else dict(ready=None, last=None, remaining=0, net_fen=0)
        rolling = day['changes'].get('rolling')
        rolling_net = rolling['sales']['full']['net_fen'] if rolling else base['net_fen']
        for level in model.TARGETS:
            target = joint_study.chosen(day, level)
            first = v['first'].get(level) if v else None
            direct = day['changes'].get('touch' + level)
            sale = direct['sales']['full'] if direct else base
            fade = day['changes'].get('confirmed' + level)
            fade_net = fade['sales']['full']['net_fen'] if fade else base['net_fen']
            values = [day['date'], day['due'], level, day['picks']['leader'], v['shares'] if v else 0,
                      base['net_fen'], v['hit'][level] if v else None, exits.clock(first['second']) if first else None,
                      sale['ready'], sale['last'], sale['remaining'], sale['net_fen'], fade_net, day['picks'][level],
                      target['hit'][level] if target else None, target['shares'] if target else 0,
                      joint_study.net(day, level, 'full')]
            for k in ('average', 'adjusted', 'gate'):
                values.extend((day['picks'][k], joint_study.net(day, k, 'full')))
            values.extend((day['rolling'], rolling_net, v['low'] if v else None, v['scores']['low'] if v else None))
            for cost in ('slow', 'slip'):
                values.append(direct['sales'][cost]['net_fen'] if direct else joint_study.net(day, 'leader', cost))
            writer.writerow(values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('tape', type=Path)
    parser.add_argument('study', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--csv', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.csv.exists() or args.output.resolve() == args.csv.resolve():
        parser.error('请分别指定新的报告和明细文件')
    panel, tape, study = (path.read_bytes() for path in (args.panel, args.tape, args.study))
    digest = sha256(panel).hexdigest()
    morning, results = json.loads(tape), json.loads(study)
    if morning['report_sha256'] != digest or results['panel_sha256'] != digest:
        parser.error('早盘或原模型的输入面板摘要不一致')
    report = analyze(json.loads(panel), morning, results)
    report.update(panel_sha256=digest, tape_sha256=sha256(tape).hexdigest(), study_sha256=sha256(study).hexdigest())
    content = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    with args.csv.open('x', encoding='utf-8-sig', newline='') as stream:
        export(report, stream)
    with args.output.open('x', encoding='utf8') as stream:
        stream.write(content + '\n')
    print(report['first'], report['last'], report['candidates'])


if __name__ == '__main__':
    main()
