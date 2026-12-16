"""Once-only closing call order and causal exits for the next session."""
from bisect import bisect_right
from dataclasses import replace
from decimal import Decimal
from operator import attrgetter

from .portfolio import Account, clock, executable, execution, fees, sell_quotes
from .replay import CLOSE, DEADLINE, OPEN, board
from .signals import side_levels

SUBMIT = CLOSE - 120
FALLBACK = DEADLINE - 300
EXITS = ('0935', '0945', '0955', 'trail')


def limit_order(market, row, budget, settings):
    code = row['code']
    minimum = 200 if board(code) == 'STAR' else 100
    _, upper = market.limits(code)
    limit = min(upper, row['price_fen'] * (10000 + settings.limit_bps) // 10000)
    if 'ceiling_fen' in row:
        limit = min(limit, row['ceiling_fen'])
    signal = market.tapes[code].anchors[-1]
    if row['price_fen'] >= upper or (signal and signal.price >= upper):
        return dict(submit=None, limit_fen=limit, requested=0, reason='signal_at_upper')
    size = min(50000, budget // limit) // 100 * 100
    while size >= minimum:
        value = size * limit
        if value + sum(fees(value, code, market, settings, False).values()) <= budget:
            break
        size -= 100
    return dict(submit=clock(SUBMIT), limit_fen=limit, requested=size if size >= minimum else 0)


def uncross(market, code, request, settings):
    """Only the incremental print across 15:00 may supply shares."""
    if not request['requested']:
        return None, request.get('reason', 'insufficient_cash')
    if market.halted(code, SUBMIT) or market.halted(code, CLOSE):
        return None, 'suspended'
    tape = market.tapes[code]
    before, after = tape.pre_close, tape.close
    if not before or not 0 < CLOSE - before.second <= settings.freshness or before.volume < 0:
        return None, 'missing_auction_base'
    if not after or not 0 <= after.second - CLOSE <= settings.freshness:
        return None, 'missing_cross'
    increase = after.volume - before.volume
    request.update(base_time=clock(before.second), cross_time=clock(after.second),
                   cross_fen=after.price, cross_volume=increase)
    low, high = market.limits(code)
    if not low <= after.price <= high or increase < 0:
        return None, 'invalid_cross'
    if not increase:
        return None, 'no_cross_volume'
    if after.price == high:
        return None, 'limit_locked'
    if after.price >= request['limit_fen']:
        return None, 'queue_unknown' if after.price == request['limit_fen'] else 'over_limit'
    capacity = increase * settings.participation_bps // 10000
    shares = min(request['requested'], capacity // 100 * 100)
    if shares < (200 if board(code) == 'STAR' else 100):
        return None, 'insufficient_cross'
    request['partial'] = shares < request['requested']
    return execution([(after.price, shares)], after, code, market, settings, False), 'bought'


def fading_volume(quotes, index, freshness):
    """Two non-overlapping 30-second changes ending at the trigger snapshot."""
    current = quotes[index]
    if current.second < OPEN + 60:
        return None
    volumes = []
    for at in (current.second - 60, current.second - 30):
        pos = bisect_right(quotes, at, hi=index, key=attrgetter('second')) - 1
        if pos < 0 or quotes[pos].second < OPEN or at - quotes[pos].second > freshness:
            return None
        volumes.append(quotes[pos].volume)
    first, middle = volumes
    if not 0 <= first < middle <= current.volume or current.volume - middle >= middle - first:
        return None
    bids = side_levels(current.bids, True)
    asks = side_levels(current.asks, False)
    if len(bids) != 5 or len(asks) != 5:
        return None
    buy = sum(n for _, n in bids)
    sell = sum(n for _, n in asks)
    if buy < sell:
        return dict(earlier_shares=middle - first, recent_shares=current.volume - middle,
                    bid_size=buy, ask_size=sell)


def exit_time(market, trade, policy, settings):
    if policy == '093030':
        return OPEN + 30, 'fixed'
    if policy in ('0935', '0945', '0955'):
        return OPEN + 60 * (int(policy[-2:]) - 30), 'fixed'
    if policy not in ('trail', 'stop', 'pullback', 'confirmed'):
        raise ValueError('未知的早盘退出规则')
    code = trade['code']
    cost = trade['buy']['levels_fen'][0][0]
    peak = 0
    quotes = market.tapes[code].exits
    for index, q in enumerate(quotes):
        if q.second + settings.reaction >= FALLBACK:
            break
        if q.second < OPEN:
            continue
        levels, _ = executable(market, code, q, True)
        if not levels:
            continue
        bid = levels[0][0]
        peak = max(peak, bid)
        stop = policy in ('trail', 'stop') and bid * 1000 <= cost * 985
        pullback = policy != 'stop' and peak * 1000 >= cost * 1015 and bid * 1000 <= peak * 995
        if pullback and policy == 'confirmed':
            confirmation = fading_volume(quotes, index, settings.freshness)
            if not confirmation:
                continue
            trade['confirmation'] = confirmation
        if stop or pullback:
            trade.update(trigger_time=clock(q.second), trigger_bid_fen=bid, peak_bid_fen=peak)
            return q.second + settings.reaction, 'stop' if stop else 'pullback'
    return FALLBACK, 'timeout'


def attempts(quotes, start, freshness):
    """First eligible snapshot per order, retry on successive minute boundaries."""
    ready = start
    for q in quotes:
        if q.second < ready:
            continue
        if q.second >= DEADLINE:
            break
        if q.second > ready + freshness:
            ready = max(ready, q.second // 60 * 60)
        if q.second <= ready + freshness:
            yield q
            ready = q.second // 60 * 60 + 60


class AuctionAccount(Account):
    def __init__(self, settings, policy):
        super().__init__(settings)
        self.policy = policy

    def place(self, market, row, trade):
        request = limit_order(market, row, trade['budget_fen'], self.settings)
        trade['auction'] = request
        return uncross(market, row['code'], request, self.settings)

    def liquidate(self, market, trade):
        code = trade['code']
        tape = market.tapes.get(code)
        if tape is None:
            return 'suspended' if market.halted(code, FALLBACK) else 'missing_replay'
        start, reason = exit_time(market, trade, self.policy, self.settings)
        trade.update(exit_reason=reason, ready=clock(start))
        quotes = attempts(tape.exits, start, self.settings.freshness)
        return sell_quotes(market, trade, self.settings, tape, start, quotes)


def scenarios(settings):
    return dict(base=settings, slip=replace(settings, slippage_bps=settings.slippage_bps + Decimal('3')),
                tight=replace(settings, limit_bps=settings.limit_bps // 2),
                thin=replace(settings, participation_bps=max(1, settings.participation_bps // 2)))
