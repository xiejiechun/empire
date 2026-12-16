"""14:50 cross section. No order or next-session inputs in the ranking."""
from bisect import bisect_left, bisect_right
from collections import Counter

from .replay import SIGNAL, Settings

METHODS = ('composite', 'liquidity', 'momentum', 'flow', 'imbalance', 'broad_market')


def side_levels(levels, descending):
    valid = []
    for price, shares in levels:
        if price <= 0 or shares <= 0:
            break
        if valid and (price >= valid[-1][0] if descending else price <= valid[-1][0]):
            return ()
        valid.append((price, shares))
    return tuple(valid)


def factors(code, anchors, market, settings, *, observe_only=False):
    if code not in market.listings:
        return 'unknown_listing'
    if market.listings[code] > market.seasoned_by:
        return 'new_listing'
    if code in market.restricted:
        return 'st_or_listing_event'
    if market.halted(code, SIGNAL):
        return 'suspended'
    if not market.reference(code):
        return 'no_previous_close'
    early, middle, now = anchors
    ages = []
    for q, cutoff in zip(anchors, (SIGNAL - 1200, SIGNAL - 600, SIGNAL), strict=True):
        if q is None or not 0 <= cutoff - q.second <= settings.freshness:
            return 'stale_window'
        if q.price <= 0 or q.amount < 0 or q.volume < 0:
            return 'missing_value'
        ages.append(cutoff - q.second)
    if now.amount < settings.min_amount * 100:
        return 'low_amount'
    if not observe_only:
        low, high = market.limits(code)
        if not low < now.price < high:
            return 'at_or_beyond_limit'
    bids, asks = side_levels(now.bids, True), side_levels(now.asks, False)
    if len(bids) != 5 or len(asks) != 5 or bids[0][0] >= asks[0][0]:
        return 'incomplete_or_invalid_book'
    if not observe_only and (bids[-1][0] < low or asks[-1][0] > high):
        return 'incomplete_or_invalid_book'
    if not (early.amount < middle.amount < now.amount and early.volume < middle.volume < now.volume):
        return 'nonpositive_increment'
    bid_size = sum(size for _, size in bids)
    ask_size = sum(size for _, size in asks)
    return dict(code=code, age_seconds=ages, price_fen=now.price, amount_fen=now.amount,
                momentum=now.price / middle.price - 1,
                volume_ratio=(now.volume - middle.volume) / (middle.volume - early.volume),
                amount_ratio=(now.amount - middle.amount) / (middle.amount - early.amount),
                imbalance=(bid_size - ask_size) / (bid_size + ask_size))


def percentiles(rows, fields):
    for key in fields:
        values = sorted(row[key] for row in rows)
        for row in rows:
            left, right = bisect_left(values, row[key]), bisect_right(values, row[key])
            row[key + '_rank'] = (left + right) / (2 * len(values))


def rank(rows, breadth, count):
    percentiles(rows, ('momentum', 'volume_ratio', 'amount_ratio', 'imbalance'))
    for row in rows:
        row['flow'] = (row['volume_ratio_rank'] + row['amount_ratio_rank']) / 2
        row['composite'] = (row['flow'] + row['momentum_rank'] + row['imbalance_rank']) / 3
    result = {}
    for name in METHODS[:-1]:
        field = 'amount_fen' if name == 'liquidity' else name
        result[name] = sorted(rows, key=lambda row: (-row[field], row['code']))[:count]
    result['broad_market'] = result['composite'] if breadth is not None and breadth >= 0.5 else []
    return result


def cross_section(market, settings: Settings):
    rows, rejected, ages = [], Counter(), []
    at_upper = []
    rising = comparable = 0
    for code, tape in market.tapes.items():
        q = tape.anchors[-1]
        if q is not None and 0 <= SIGNAL - q.second:
            ages.append(SIGNAL - q.second)
            ref = market.reference(code)
            if (ages[-1] <= settings.freshness and q.price > 0 and ref
                    and not market.halted(code, SIGNAL)):
                comparable += 1
                rising += int(q.price > ref)
        candidate = factors(code, tape.anchors, market, settings)
        if isinstance(candidate, str):
            rejected[candidate] += 1
            if candidate == 'at_or_beyond_limit' and q.price == market.limits(code)[1]:
                at_upper.append(dict(code=code, upper_fen=q.price, age_seconds=SIGNAL - q.second))
        else:
            rows.append(candidate)
    breadth = rising / comparable if comparable else None
    ages.sort()
    info = dict(date=market.day, eligible=len(rows), rejected=dict(rejected), at_upper_1450=at_upper,
                breadth=breadth, breadth_sample=comparable, rising=rising,
                stale_1450=len(market.tapes) - bisect_right(ages, settings.freshness),
                age_median_s=ages[len(ages) // 2] if ages else None,
                age_p95_s=ages[int(len(ages) * 0.95)] if ages else None,
                eligible_by_market=dict(Counter(row['code'][-2:] for row in rows)))
    return info, rows


def select(market, settings: Settings):
    info, rows = cross_section(market, settings)
    return info, rank(rows, info['breadth'], settings.count)
