"""Cash-constrained paper accounts. Each position has exactly one exit morning."""
from collections import Counter
from decimal import ROUND_HALF_UP

from .replay import CLOSE_AUCTION, DEADLINE, OPEN, SIGNAL, board, cents
from .signals import side_levels


def clock(second):
    return f'{second // 3600:02}:{second // 60 % 60:02}:{second % 60:02}'


def fees(value, code, market, settings, sell):
    def rounded(rate):
        return int((value * rate).to_integral_value(rounding=ROUND_HALF_UP))

    key = 'sell_rate' if sell else 'buy_rate'
    transfer = market.rates['transfer_fee', code[-2:], 'ALL', key]
    stamp = market.rates['stamp_duty', 'CN', 'ALL', key]
    return dict(commission=max(cents(settings.minimum_fee), rounded(settings.commission_bps / 10000)),
                transfer=rounded(transfer), stamp=rounded(stamp),
                slippage=rounded(settings.slippage_bps / 10000))


def executable(market, code, quote, sell):
    if market.halted(code, quote.second):
        return (), 'suspended'
    if not market.reference(code):
        return (), 'missing_reference'
    low, high = market.limits(code)
    if not low <= quote.price <= high:
        return (), 'invalid_price'
    bids = side_levels(quote.bids, True)
    asks = side_levels(quote.asks, False)
    if bids and asks and bids[0][0] >= asks[0][0]:
        return (), 'crossed_book'
    levels = bids if sell else asks
    if not levels:
        locked = quote.price == (low if sell else high)
        return (), 'limit_locked' if locked else 'empty_book'
    if any(not low <= price <= high for price, _ in levels):
        return (), 'outside_limits'
    return levels, None


def sweep(levels, requested, depth_pct, consumed):
    # Repeated snapshots at a price do not establish replenishment.
    fills = []
    for price, shown in levels:
        available = max(0, shown * depth_pct // 100 - consumed.get(price, 0))
        taken = min(available, requested)
        if taken:
            fills.append((price, taken))
            requested -= taken
        if not requested:
            break
    return fills


def execution(fills, quote, code, market, settings, sell):
    shares = sum(n for _, n in fills)
    value = sum(p * n for p, n in fills)
    costs = fees(value, code, market, settings, sell)
    cash = (value if sell else -value) - sum(costs.values())
    return dict(time=clock(quote.second), shares=shares, levels_fen=fills,
                value_fen=value, fees_fen=costs, cash_delta_fen=cash)


def buy(market, code, budget, settings):
    quote = market.tapes[code].entry
    ready = SIGNAL + settings.lag
    if not quote or not ready <= quote.second <= ready + settings.freshness or quote.second >= CLOSE_AUCTION:
        return None, 'no_timely_ask'
    levels, reason = executable(market, code, quote, False)
    if reason:
        return None, reason
    minimum = 200 if board(code) == 'STAR' else 100
    # Use conservative 100-share steps for every market. Size against actual depth and cash.
    requested = min(budget // levels[0][0], 50000) // 100 * 100
    if requested < minimum:
        return None, 'insufficient_cash'
    depth = sum(shown * settings.depth_pct // 100 for _, shown in levels)
    size = min(requested, depth // 100 * 100)
    if size < minimum:
        return None, 'insufficient_depth'
    while size >= minimum:
        fills = sweep(levels, size, settings.depth_pct, {})
        result = execution(fills, quote, code, market, settings, False)
        if -result['cash_delta_fen'] <= budget:
            return result, 'bought'
        size -= 100
    return None, 'insufficient_cash'


def sell(market, trade, settings):
    code = trade['code']
    tape = market.tapes.get(code)
    start = 9 * 3600 + settings.sell_minute * 60
    if tape is None:
        return 'suspended' if market.halted(code, start) else 'missing_replay'
    return sell_quotes(market, trade, settings, tape, start, tape.exits)


def sell_quotes(market, trade, settings, tape, start, quotes):
    code = trade['code']
    trade['exit_missing_auction'] = tape.missing_auction
    consumed = Counter()
    reason = 'no_timely_bid'
    for quote in quotes:
        if not start <= quote.second < DEADLINE:
            continue
        levels, reason = executable(market, code, quote, True)
        if reason:
            continue
        fills = sweep(levels, trade['remaining'], settings.depth_pct, consumed)
        if not fills:
            reason = 'insufficient_depth'
            continue
        order = execution(fills, quote, code, market, settings, True)
        trade['sales'].append(order)
        trade['remaining'] -= order['shares']
        consumed.update(dict(fills))
        if not trade['remaining']:
            return 'sold'
    return 'partial' if trade['sales'] else reason


class Account:
    def __init__(self, settings):
        self.settings = settings
        self.cash = settings.capital * 100
        self.receivable = 0
        self.holdings = {}
        self.orders = []
        self.curve = []

    def place(self, market, row, trade):
        return buy(market, row['code'], trade['budget_fen'], self.settings)

    def liquidate(self, market, trade):
        return sell(market, trade, self.settings)

    def budgets(self, picks):
        return [self.cash // self.settings.count] * len(picks)

    def enter(self, market, picks, following):
        for row, budget in zip(picks, self.budgets(picks), strict=True):
            code = row['code']
            trade = dict(date=market.day, due=following, code=code, budget_fen=budget,
                         buy=None, sales=[], remaining=0, dividend_fen=0)
            self.orders.append(trade)
            if code in self.holdings:
                trade['status'] = 'already_held'
                continue
            order, status = self.place(market, row, trade)
            trade.update(buy=order, status=status)
            if order:
                self.cash += order['cash_delta_fen']
                trade.update(remaining=order['shares'], mark_fen=row['price_fen'])
                self.holdings[code] = trade

    def morning(self, market):
        marked = 0
        stale = []
        for code, trade in list(self.holdings.items()):
            if code in market.actions:
                cash, shares, rights, _ = market.actions[code]
                if shares or rights:
                    raise ValueError(f'{market.day} {code} 持仓送转、缩股或配股需另核，停止收益计算')
                credit = cents(cash * trade['remaining'])
                self.receivable += credit
                trade['dividend_fen'] += credit
            if trade['due'] == market.day:
                trade['status'] = self.liquidate(market, trade)
                proceeds = sum(o['cash_delta_fen'] for o in trade['sales'])
                self.cash += proceeds
                if not trade['remaining']:
                    trade['net_fen'] = trade['buy']['cash_delta_fen'] + proceeds + trade['dividend_fen']
                    del trade['mark_fen']
                    del self.holdings[code]
                    continue
            tape = market.tapes.get(code)
            mark = tape.mark if tape else None
            if mark and OPEN <= mark.second < DEADLINE and mark.price > 0:
                trade['mark_fen'] = mark.price
                if DEADLINE - mark.second > self.settings.freshness:
                    stale.append(code)
            else:
                trade['mark_fen'] = market.reference(code) or trade['mark_fen']
                stale.append(code)
            marked += trade['remaining'] * trade['mark_fen']
        equity = self.cash + marked + self.receivable
        self.curve.append(dict(date=market.day, cash_fen=self.cash, marked_fen=marked,
                               receivable_fen=self.receivable, stale_marks=stale, equity_fen=equity))

    def report(self):
        initial = peak = self.settings.capital * 100
        drawdown = 0
        for item in self.curve:
            value = item['equity_fen']
            peak = max(peak, value)
            drawdown = max(drawdown, 1 - value / peak)
        bought = [t for t in self.orders if t['buy']]
        sold = [t for t in bought if t['status'] == 'sold']
        buy_value = sum(t['buy']['value_fen'] for t in bought)
        sale_value = sum(order['value_fen'] for t in sold for order in t['sales'])
        closed_cost = sum(t['buy']['value_fen'] for t in sold)
        closed_net = sum(t['net_fen'] for t in sold)
        shares = sum(t['buy']['shares'] for t in bought)
        remaining = sum(t['remaining'] for t in bought)
        total_costs = Counter()
        for trade in bought:
            for order in [trade['buy'], *trade['sales']]:
                total_costs.update(order['fees_fen'])
        end = self.curve[-1]['equity_fen']
        summary = dict(orders=len(self.orders), bought=len(bought), sold_by_10=len(sold),
                       open_positions=len(self.holdings), unsold_shares=remaining,
                       buy_rate=len(bought) / len(self.orders) if self.orders else None,
                       exit_rate=len(sold) / len(bought) if bought else None,
                       shares_bought=shares, share_exit_rate=1 - remaining / shares if shares else None,
                       status=dict(Counter(t['status'] for t in self.orders)),
                       buy_value_fen=buy_value, closed_gross_fen=sale_value - closed_cost,
                       closed_pnl_fen=closed_net,
                       closed_net_per_yuan=closed_net / closed_cost if closed_cost else None,
                       fees_fen=dict(total_costs), net_fen=end - initial,
                       net_return=end / initial - 1, max_drawdown=drawdown,
                       wins=sum(t['net_fen'] > 0 for t in sold))
        return dict(summary=summary, equity=self.curve, trades=self.orders)
