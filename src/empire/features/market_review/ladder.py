"""Single-day ladder presentation, reusing the canonical streak calculation."""
from collections import defaultdict


def empty_ladder(issue=''):
    return dict(groups=None, first_boards=None, unverified=None, total=None,
                height=None, chain=None, observed_at=None, issue=issue)


def read_ladder(rows, day, summary):
    if summary['up'] is None:
        return empty_ladder('所选日缺少完整涨停池')
    details = rows('SELECT unified_code,name,change_rate,order_amount,open_num,reason_type,'
        'limit_up_type,high_days,top_concept,first_limit_up_time,last_limit_up_time '
        'FROM yuanhang_limit_member WHERE trade_date=:day '
        "AND pool_type='limit_up_pool' ORDER BY unified_code LIMIT 10001", day=day)
    if len(details) > 10000:
        raise ValueError('当日涨停池超过梯队容量10000只')
    streaks = {r['unified_code']: r['streak'] for r in summary['rows']}
    if len(details) != len(streaks) or {r['unified_code'] for r in details} != set(streaks):
        raise ValueError('梯队详情与涨停计算证券集合不一致')
    groups, first, unknown = defaultdict(list), [], []
    for row in details:
        row['streak'] = streaks[row['unified_code']]
        for field in ('first_limit_up_time', 'last_limit_up_time'):
            value = row[field]
            row[field] = value if value is not None and value.date() == day else None
        if row['streak'] is None:
            unknown.append(row)
        elif row['streak'] == 1:
            first.append(row)
        else:
            groups[row['streak']].append(row)
    return dict(groups=[dict(height=h, stocks=groups[h]) for h in sorted(groups, reverse=True)],
                first_boards=first, unverified=unknown, total=summary['up'], height=summary['height'],
                chain=summary['chain'], observed_at=summary['observed'],
                issue='部分证券连板起点待核实，整体高度与连板统计暂不可用' if unknown else '')
