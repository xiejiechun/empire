"""As-of opening risk profiles and the 14:50 cross section for closing orders."""
from collections import Counter, deque
from dataclasses import replace
from statistics import fmean, median

from sqlalchemy import text

from empire.features.market_review.factor_formula import valid_price

from .auction import limit_order
from .portfolio import clock
from .replay import CLOSE_AUCTION, RECHECK, SIGNAL
from .signals import cross_section, percentiles
from .volume import path_features

WINDOW = 60
POOL_SIZE = 120
MODELS = ('turnover', 'gap', 'downside', 'volume', 'regime', 'indicative')


def daily_bars(conn, day):
    """Preserve missing market days. A gap may never span a suspension or an ex date."""
    actions = set(conn.execute(text(
        'SELECT unified_code FROM yuanhang_corporate_action WHERE ex_date=:day'), dict(day=day)).scalars())
    sql = text('SELECT p.unified_code,p.open,p.close,p.amount_yuan,p.volume_shares '
               'FROM yuanhang_daily_price p FORCE INDEX (idx_yuanhang_price_date) '
               f'WHERE p.trade_date=:day AND p.volume_shares>0 AND {valid_price("p")}')
    bars = {code: (None if code in actions else opening, close, amount, volume)
            for code, opening, close, amount, volume in conn.execute(sql, dict(day=day))}
    if not bars:
        raise ValueError(f'{day} 无有效日线，无法估计开盘风险')
    return bars


def profile(values):
    """Gaps are in chronological order, with None for an unobserved pair."""
    known = [v for v in values if v is not None]
    if len(known) < 50:
        return None
    bounded = [max(-0.03, min(0.03, v)) if v is not None else None for v in values]
    blocks = [fmean(v for v in bounded[i:i + 20] if v is not None) for i in range(0, WINDOW, 20)]
    mean = fmean(v for v in bounded if v is not None)
    downside = fmean(min(0, v) for v in bounded if v is not None)
    return dict(observations=len(known), gap=mean, downside=mean + 0.5 * downside,
                gap_blocks=blocks, loss_frequency=sum(v <= -0.015 for v in known) / len(known))


class OpeningHistory:
    def __init__(self):
        self.previous = {}
        self.days = deque(maxlen=WINDOW)

    def advance(self, day, bars):
        if self.days and self.days[-1][0] >= day:
            raise ValueError('日线学习日期须严格递增')
        observations = {}
        for code, (opening, close, amount, volume) in bars.items():
            previous = self.previous.get(code)
            gap = float((opening - previous) / previous) if opening and previous else None
            change = float((close - previous) / previous) if gap is not None else None
            observations[code] = (gap, int(amount or 0), int(volume), change)
        if self.previous:
            self.days.append((day, observations))
        self.previous = {code: bar[1] for code, bar in bars.items()}

    def shortlist(self, day, *, count=POOL_SIZE):
        if len(self.days) != WINDOW or self.days[-1][0] >= day:
            raise ValueError('须使用信号日前 61 个交易日的日线')
        observations = [rows for _, rows in self.days]
        profiles = {}
        for code in self.previous:
            recent = [d[code] for d in observations[-20:] if code in d and d[code][1] > 0]
            if len(recent) < 18:
                continue
            turnover = median(r[1] for r in recent)
            if turnover < 100_000_000:
                continue
            stats = profile([d[code][0] if code in d else None for d in observations])
            if stats:
                profiles[code] = dict(**stats, turnover=turnover, typical_shares=median(r[2] for r in recent))
        pools = {key: sorted(profiles, key=lambda k: (-profiles[k][key], k))[:count]
                 for key in ('turnover', 'gap', 'downside')}
        return pools, profiles


def indication(tape, settings):
    q = tape.indicative
    if not q or q.second < CLOSE_AUCTION or not 0 <= RECHECK - q.second <= settings.freshness:
        return dict(reason='missing_or_stale')
    if not q.bids or not q.asks or q.bids[0] != q.asks[0] or min(q.bids[0]) <= 0:
        return dict(time=clock(q.second), reason='ambiguous_indication')
    price, volume = q.bids[0]
    return dict(time=clock(q.second), indicative_fen=price, indicated_shares=volume)


def recheck(row, tape, settings):
    result = dict(code=row['code'], accepted=False, **indication(tape, settings))
    if 'reason' in result:
        return result
    price = result['indicative_fen']
    accept = 990 * row['price_fen'] <= price * 1000 <= 1003 * row['price_fen']
    result.update(accepted=accept, reason='ok' if accept else 'moved')
    return result


def regime(market, codes, settings):
    changes = []
    for code in codes:
        tape = market.tapes.get(code)
        q = tape.anchors[-1] if tape else None
        ref = market.reference(code)
        if (q and 0 <= SIGNAL - q.second <= settings.freshness and q.price > 0
                and ref and not market.halted(code, SIGNAL)):
            changes.append(q.price > ref)
    breadth = fmean(changes) if changes else None
    return dict(known=len(changes), rising=sum(changes), breadth=breadth,
                active=len(changes) >= 100 and breadth >= 0.35)


def qualifies(row):
    return (median(row['gap_blocks']) >= 0.0015 and row['loss_frequency'] <= 0.15
            and 0.6 <= row['relative_volume'] <= 2.5 and -0.02 <= row['premium'] <= 0.03
            and row['drawdown'] >= -0.04 and abs(row['momentum']) <= 0.015 and row['spread'] <= 0.002)


def eligible_rows(market, codes, profiles, settings):
    # A position needing a morning exit cannot extend today's afternoon universe.
    universe = replace(market, tapes={k: t for k, t in market.tapes.items() if k in codes})
    info, candidates = cross_section(universe, settings)
    rows, excluded = {}, Counter()
    budget = settings.capital * 100 // settings.count
    for row in candidates:
        code = row['code']
        factors = path_features(market, row)
        if not factors:
            excluded['incomplete_path_or_book'] += 1
            continue
        request = limit_order(market, row, budget, settings)
        if not request['requested']:
            excluded['nominal_budget'] += 1
            continue
        rows[code] = dict(**row, **profiles[code], **factors, limit_fen=request['limit_fen'],
                          relative_volume=factors['volume'] / profiles[code]['typical_shares'])

    info.update(history_pool=len(profiles), shortlist=len(codes), absent=sorted(codes - market.tapes.keys()),
                excluded=dict(excluded))
    return info, rows


def prepare(market, pools, profiles, settings):
    codes = set().union(*pools.values())
    info, rows = eligible_rows(market, codes, profiles, settings)

    def top(group, key):
        return sorted(group, key=lambda r: (-r[key], r['code']))[:settings.count]

    groups = {k: [rows[code] for code in pool if code in rows] for k, pool in pools.items()}
    picks = {k: top(group, k) for k, group in groups.items()}
    risk = groups['downside']
    percentiles(risk, ('downside', 'up_share', 'pressure', 'spread'))
    for row in risk:
        row['score'] = (3 * row['downside_rank'] + row['up_share_rank']
                        + row['pressure_rank'] + 1 - row['spread_rank']) / 6
    filtered = [row for row in risk if qualifies(row)]
    state = regime(market, pools['turnover'], settings)
    picks['volume'] = top(filtered, 'score')
    picks['regime'] = picks['volume'] if state['active'] else []
    info.update(pool_sizes={k: len(v) for k, v in groups.items()}, regime=state, volume_eligible=len(filtered))
    return info, picks, rows


def select(market, pools, profiles, settings):
    info, picks, _ = prepare(market, pools, profiles, settings)
    return info, picks


def confirm(market, picks, settings):
    checks = [recheck(r, market.tapes[r['code']], settings) for r in picks['regime']]
    picks['indicative'] = [row for row, check in zip(picks['regime'], checks, strict=True)
                           if check['accepted']]
    return checks


def discounted(market, picks, settings):
    result = []
    for row in picks:
        code = row['code']
        q = market.tapes[code].continuous_end
        if (not q or not 0 <= CLOSE_AUCTION - 1 - q.second <= settings.freshness
                or q.volume <= 0 or market.halted(code, q.second)):
            continue
        low, high = market.limits(code)
        limit = min(row['limit_fen'], q.price * 9985 // 10000)
        if low <= limit and q.price <= high:
            result.append(dict(row, limit_fen=limit, ceiling_fen=limit,
                               reference_time=clock(q.second), reference_fen=q.price))
    return result
