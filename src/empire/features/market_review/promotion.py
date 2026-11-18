"""Previous-session cohorts, without inferring prices or missing pool contents."""
from decimal import Decimal

from .model import ratio


def empty_promotion(issue=''):
    return dict(previous_date=None, first=None, second=None, broken=None,
                leaders=None, previous_height=None, issue=issue)


def cohorts(previous, current):
    if previous is None or previous['up'] is None or current['up'] is None:
        return empty_promotion('缺少本日或前一交易日完整涨停池')
    if any(r['streak'] is None for r in previous['rows']):
        return empty_promotion('前一交易日连板起点待核实')
    today = {r['unified_code']: r for r in current['rows']}
    prior = sorted(previous['rows'], key=lambda r: (-r['streak'], r['unified_code']))
    stocks = [dict(unified_code=r['unified_code'],
                   name=today.get(r['unified_code'], r)['name'], previous_height=r['streak'],
                   current_height=r['streak'] + 1 if r['unified_code'] in today else 0,
                   change_rate=today.get(r['unified_code'], {}).get('change_rate'), close=None)
              for r in prior]
    def cohort(height):
        members = [r for r in stocks if r['previous_height'] == height]
        promoted = [r for r in members if r['current_height'] > 0]
        return dict(total=len(members), promoted=len(promoted),
                    rate=ratio(len(promoted), len(members)), stocks=promoted)
    height = max((r['previous_height'] for r in stocks), default=0)
    return dict(previous_date=previous['day'], first=cohort(1), second=cohort(2),
                broken=[r for r in stocks if r['previous_height'] >= 2 and not r['current_height']],
                leaders=[r for r in stocks if r['previous_height'] == height] if height >= 2 else [],
                previous_height=height, issue='')


def read_promotion(rows, day, previous, current):
    value = cohorts(previous, current)
    if value['first'] is None:
        return value
    quotes = rows('SELECT p.unified_code,q.close,g.change_ratio FROM yuanhang_limit_member p '
        'LEFT JOIN yuanhang_daily_price q ON q.unified_code=p.unified_code AND q.trade_date=:day '
        'LEFT JOIN graymarket_daily g ON g.unified_code=p.unified_code AND g.trade_date=:day '
        "WHERE p.trade_date=:previous AND p.pool_type='limit_up_pool' "
        'ORDER BY p.unified_code LIMIT 10001', day=day, previous=previous['day'])
    expected = {r['unified_code'] for r in previous['rows']}
    if len(quotes) > 10000 or len(quotes) != len(expected) or {r['unified_code'] for r in quotes} != expected:
        raise ValueError('晋级断板行情关联与前日涨停证券集合不一致或超过容量')
    quotes = {r['unified_code']: r for r in quotes}
    for stock in [*value['first']['stocks'], *value['second']['stocks'], *value['broken'], *value['leaders']]:
        quote = quotes[stock['unified_code']]
        stock['close'] = quote['close']
        if stock['change_rate'] is None and quote['change_ratio'] is not None:
            stock['change_rate'] = quote['change_ratio'] * Decimal(100)
    return value
