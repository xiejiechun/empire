"""Versioned, deterministic closing observations over already verified facts."""
from decimal import Decimal

VERSION = '收盘规则 v1'
LIMITS = [
    '涨跌家数只代表资金榜样本，涨跌停沿用来源池范围；不外推为全市场。',
    '行业按当前成分股回看并按已覆盖合计排名，单日流入领先不等于确认题材主线。',
    '未续板只表示不在本日完整涨停池，不直接判断炸板或停牌。',
    '没有统一题材及盘中资金证据时，不推断题材主线、板块间资金转移或市场周期，也不预测次日收益。',
]


def pct(count, total):
    return f'{Decimal(count) * 100 / Decimal(total):.2f}%'


def money(value):
    return f'{Decimal(str(value)) / Decimal(100000000):+.2f}亿'


def item(ident, label, rule):
    return dict(id=ident, label=label, title='数据待核实', evidence=[], missing=[], rule=rule)


def market_structure(data):
    value = item('structure', '结构', '同一完整资金榜样本内比较上涨与下跌家数；相等只称持平。涨跌停数量独立展示。')
    counts = [data.get(k) for k in ('advance', 'decline', 'flat')]
    total = data.get('fund_count')
    if (type(total) is int and total > 0 and all(type(n) is int and n >= 0 for n in counts)
            and sum(counts) == total):
        up, down, flat = counts
        direction = '上涨多于下跌' if up > down else '下跌多于上涨' if down > up else '涨跌家数持平'
        value['title'] = f'资金榜样本：{direction}'
        value['evidence'].append(f'样本{total}只：上涨{up}只（{pct(up, total)}）、下跌{down}只（{pct(down, total)}）、平盘{flat}只。')
    else:
        value['missing'].append('完整资金榜样本涨跌家数')
    up, down = data.get('limit_up'), data.get('limit_down')
    if up is not None and down is not None:
        value['evidence'].append(f'来源池涨停{up}只、跌停{down}只。')
        if value['title'] == '数据待核实':
            value['title'] = '涨跌停数量已确认，市场广度待核实'
    else:
        value['missing'].append('完整涨跌停池数量')
    return value


def relay_structure(data):
    value = item('relay', '接力', '比较两日已确认最高连续板；未续板严格超过昨日连板群体一半才称多数，空群体不计算比例。')
    ladder, promotion = data.get('ladder') or {}, data.get('promotion') or {}
    height, prior = ladder.get('height'), promotion.get('previous_height')
    if height is not None:
        value['title'] = '当日无涨停证券' if height == 0 else '当日仅有首板' if height == 1 else '当前连板高度已确认'
        if prior is not None:
            direction = '抬升' if height > prior else '回落' if height < prior else '持平'
            value['title'] = f'连板高度{direction}' if height >= 2 else f'{value["title"]}，高度{direction}'
            value['evidence'].append(f'最高连续板{prior}→{height}板，本日连板{ladder["chain"]}只。')
        else:
            value['evidence'].append(f'本日最高连续板{height}板，连板{ladder["chain"]}只。')
    else:
        value['missing'].append('本日完整连板高度')
    if promotion.get('first') is not None and promotion.get('second') is not None:
        parts = []
        for key, name in (('first', '一进二'), ('second', '二进三')):
            cohort = promotion[key]
            parts.append(f'{name}{cohort["promoted"]}/{cohort["total"]}' +
                         (f'（{pct(cohort["promoted"], cohort["total"])}）' if cohort['total'] else '（无适用样本）'))
        value['evidence'].append('，'.join(parts) + '。')
        if ladder.get('groups') is not None and not ladder.get('unverified'):
            broken = len(promotion['broken'])
            total = broken + sum(len(g['stocks']) for g in ladder['groups'] if g['height'] >= 3)
            if total:
                value['evidence'].append(f'昨日连板{total}只，未续板{broken}只（{pct(broken, total)}）。')
                if broken * 2 > total:
                    value['title'] += '，昨日连板多数未续板'
            else:
                value['evidence'].append('昨日无连板样本，未续板比例不适用。')
    else:
        value['missing'].append('前一交易日完整连板群体及晋级结果')
    return value


def capital_direction(data):
    value = item('capital', '资金', '按含暗盘模型净流量正、负或零归纳当日方向；行业仅陈述当前成分已覆盖合计的排名和覆盖。')
    flow, total = data.get('main_flow_yuan'), data.get('fund_count')
    if flow is not None and total:
        sign = Decimal(str(flow))
        value['title'] = '含暗盘主力资金净流入' if sign > 0 else '含暗盘主力资金净流出' if sign < 0 else '模型测算资金净流量为零'
        value['evidence'].append(f'资金榜{total}只，含暗盘主力净流量{money(flow)}（来源模型测算）。')
    else:
        value['missing'].append('完整资金榜含暗盘主力净流量')
    sectors = (data.get('capital') or {}).get('sectors') or {}
    for key, label in (('inflow', '流入'), ('outflow', '流出')):
        rows = sectors.get(key)
        if rows is None:
            value['missing'].append(f'行业资金{label}汇总')
        elif rows:
            row = rows[0]
            coverage = '完整覆盖' if row['covered_count'] == row['member_count'] else '部分覆盖'
            value['evidence'].append(f'按当前成分股回看，已覆盖合计{label}领先：{row["name"]}{money(row["amount_yuan"])}，覆盖{row["covered_count"]}/{row["member_count"]}只（{coverage}）。')
        else:
            value['evidence'].append(f'已覆盖行业无净{label}合计。')
    if flow is not None and total:
        value['evidence'].append(f'含暗盘模型净流量原值：{Decimal(str(flow)):f}元。')
    return value


def build_judgments(data):
    if data.get('status') != 'closed':
        return dict(version=VERSION, items=[], limits=LIMITS,
                    issue='所选日尚无可用收盘判断，请核对日历及收盘状态')
    return dict(version=VERSION, items=[market_structure(data), relay_structure(data), capital_direction(data)],
                limits=LIMITS, issue='')
