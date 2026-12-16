"""Point-in-time co-movement and prior-session flow signals for the 14:50 auction study."""
from collections import Counter
from statistics import StatisticsError, correlation, fmean, median

from sqlalchemy import text

from empire.features.graymarket.contract import CONTRACT, FIELDS, digest
from empire.features.graymarket.dataset import read_rows

from .replay import SIGNAL
from .signals import percentiles

LOOKBACK = 40
FLOW = FIELDS.index('main_flow') + 1
SCORES = ('quality', 'link', 'funds', 'combined', 'flow_ratio', 'up_share', 'pressure')


def read_flow(conn, day):
    head = conn.execute(text(
        'SELECT row_count,contract_version,content_hash FROM graymarket_day WHERE trade_date=:day'
    ), dict(day=day)).first()
    if not head:
        return {}
    rows = read_rows(conn, day.isoformat())
    if not rows or tuple(head) != (len(rows), CONTRACT, digest(rows)):
        raise ValueError(f'{day} 资金榜条数、版本或摘要不符')
    return {row[0]: int(row[FLOW]) for row in rows}


def prior_flows(conn, history, day, cached):
    dates = [d for d, _ in list(history.days)[-3:]]
    if len(dates) != 3 or dates[-1] >= day:
        raise ValueError('资金榜须取信号日之前三个交易日')
    return {d: cached[d] if d in cached else read_flow(conn, d) for d in dates}


def flow_features(code, flows, recent):
    values, amounts = [], []
    for day, bars in recent:
        if code not in flows[day] or code not in bars or bars[code][1] <= 0:
            return None
        values.append(flows[day][code])
        amounts.append(bars[code][1])
    return dict(main_yuan=values, flow_ratio=sum(values) / sum(amounts),
                inflow_days=sum(v > 0 for v in values))


def residuals(history, codes):
    """Demean by the daily market median before matching within the historical shortlist."""
    days = list(history.days)[-LOOKBACK:]
    series = {code: {} for code in sorted(codes)}
    for day, bars in days:
        changes = {c: max(-0.1, min(0.1, v[3])) for c, v in bars.items() if v[3] is not None}
        if not changes:
            continue
        center = median(changes.values())
        for code in series:
            if code in changes:
                series[code][day] = changes[code] - center
    return series


def neighbors(code, series):
    matches = []
    own = series[code]
    for other, values in series.items():
        if other == code:
            continue
        dates = [day for day in own if day in values]
        if len(dates) < 32:
            continue
        try:
            corr = correlation([own[d] for d in dates], [values[d] for d in dates])
        except StatisticsError:
            continue
        if corr >= 0.25:
            matches.append((corr, other, len(dates)))
    return sorted(matches, key=lambda item: (-item[0], item[1]))[:8]


def moves(market, codes, settings):
    result = {}
    for code in codes:
        tape = market.tapes.get(code)
        ref = market.reference(code)
        if not tape or not ref or market.halted(code, SIGNAL):
            continue
        _, middle, now = tape.anchors
        if (middle and now and 0 <= SIGNAL - now.second <= settings.freshness
                and 0 <= SIGNAL - 600 - middle.second <= settings.freshness
                and min(middle.price, now.price) > 0 and not market.halted(code, SIGNAL - 600)):
            result[code] = (now.price / ref - 1, now.price / middle.price - 1)
    return result


def link_features(code, series, current):
    # Freeze the eight historical neighbors before checking which quotes are timely.
    peers = [dict(code=c, correlation=r, days=n, change=current[c][0], tail=current[c][1])
             for r, c, n in neighbors(code, series) if c in current]
    if len(peers) < 3 or code not in current:
        return None
    change = fmean(p['change'] for p in peers)
    return dict(peers=peers, group_change=change, group_tail=fmean(p['tail'] for p in peers),
                relative=current[code][0] - change)


def rank(rows):
    percentiles(rows, ('downside', 'spread', 'volatility', 'loss_frequency', 'flow_ratio',
                       'inflow_days', 'up_share', 'pressure', 'group_change', 'group_tail', 'relative'))
    for row in rows:
        quality = (row['downside_rank'] + 2 - row['volatility_rank'] - row['spread_rank']) / 3
        link = (row['group_change_rank'] + row['group_tail_rank'] + row['relative_rank']) / 3
        funds = (row['flow_ratio_rank'] + row['inflow_days_rank']
                 + row['up_share_rank'] + row['pressure_rank']) / 4
        row.update(quality=quality, link=link, funds=funds, linked=(quality + link) / 2,
                   funded=(quality + funds) / 2, combined=(quality + funds + link) / 3,
                   risk=(row['loss_frequency_rank'] + row['volatility_rank']) / 2)
    percentiles(rows, ('quality', 'link', 'funds', 'combined'))


def qualifies(row):
    return (row['loss_frequency'] <= 0.15 and 0.5 <= row['relative_volume'] <= 2.5
            and row['drawdown'] >= -0.04 and abs(row['momentum']) <= 0.015 and row['spread'] <= 0.002)


def select(market, history, codes, flows, eligible, info, baseline, settings):
    series = residuals(history, codes)
    current = moves(market, codes, settings)
    recent = list(history.days)[-3:]
    rows, excluded = [], Counter()
    for code, row in eligible.items():
        if not qualifies(row):
            excluded['risk_or_volume'] += 1
            continue
        flow = flow_features(code, flows, recent)
        if not flow:
            excluded['missing_flow_or_amount'] += 1
            continue
        links = link_features(code, series, current)
        if not links:
            excluded['insufficient_peers'] += 1
            continue
        rows.append(dict(row, **flow, **links))
    rank(rows)
    picks = {'regime': baseline}
    active = info['regime']['active']
    for key in ('quality', 'linked', 'funded', 'combined'):
        top = sorted(rows, key=lambda r: (-r[key], r['code']))[:settings.count]
        picks[key] = top if active else []
        if key == 'combined':
            picks['unfiltered'] = top
    info.update(common_pool=len(rows), peer_excluded=dict(excluded), peer_start=history.days[-LOOKBACK][0],
                flow_history=[dict(date=d, rows=len(records)) for d, records in flows.items()])
    return picks, rows
