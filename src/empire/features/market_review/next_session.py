"""Verify the selected close's observation targets against the following close."""
from datetime import time


def _promotion(stocks, next_codes):
    if stocks is None:
        return None
    return dict(total=len(stocks), promoted=sum(stock['unified_code'] in next_codes for stock in stocks))


def _read_boards(rows, day, following, ladder, outcome):
    height = ladder['height']
    if height is None:
        return
    members = rows(
        'SELECT p.source_total,m.unified_code FROM yuanhang_limit_pool p '
        'LEFT JOIN yuanhang_limit_member m ON m.trade_date=p.trade_date AND m.pool_type=p.pool_type '
        'WHERE p.trade_date=:following AND p.pool_type=\'limit_up_pool\' AND p.filter_text=('
        'SELECT filter_text FROM yuanhang_limit_pool WHERE trade_date=:day AND pool_type=p.pool_type) '
        'ORDER BY m.unified_code LIMIT 10001', day=day, following=following)
    if not members:
        return
    codes = {row['unified_code'] for row in members if row['unified_code'] is not None}
    if len(members) > 10000 or len(codes) != members[0]['source_total']:
        return
    outcome['limit_up'] = len(codes)
    first = ladder['first_boards']
    if height:
        leaders = first if height == 1 else next(
            (group['stocks'] for group in ladder['groups'] if group['height'] == height), None)
        outcome['leaders'] = _promotion(leaders, codes)
    outcome['first'] = _promotion(first, codes)


def _read_sector(rows, day, sector):
    # The baseline already verified the industry directory in this same read snapshot.
    funds = rows(
        'SELECT h.row_count,COUNT(g.unified_code) AS actual '
        'FROM graymarket_day h LEFT JOIN graymarket_daily g ON g.trade_date=h.trade_date '
        'WHERE h.trade_date=:day GROUP BY h.row_count', day=day)
    if not funds or not funds[0]['actual'] or funds[0]['actual'] != funds[0]['row_count']:
        return None
    totals = rows(
        'SELECT COUNT(*) AS member_count,COUNT(g.main_flow) AS covered_count,SUM(g.main_flow) AS amount_yuan '
        'FROM industry_member m LEFT JOIN graymarket_daily g '
        'ON g.unified_code=m.unified_code AND g.trade_date=:day '
        'WHERE m.industry_code=:code', day=day, code=sector['industry_code'])
    total = totals[0]
    if not total['covered_count'] or total['member_count'] != sector['member_count']:
        return None
    return dict(industry_code=sector['industry_code'], **total)


def read_next_session(rows, day, following, now, result):
    if following is None:
        return None
    pending = following > now.date() or (following == now.date() and now.time() < time(15, 30))
    outcome = dict(date=following, status='pending' if pending else 'closed',
                   limit_up=None, leaders=None, first=None, sector=None)
    if not pending:
        _read_boards(rows, day, following, result['ladder'], outcome)
        inflow = result['capital']['sectors']['inflow']
        if inflow:
            outcome['sector'] = _read_sector(rows, following, inflow[0])
    return outcome
