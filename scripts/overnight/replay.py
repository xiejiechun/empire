"""Read one consistent session at a time. Prices and amounts below are in fen."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from hashlib import sha256
from itertools import batched

from sqlalchemy import bindparam, text

from empire.core.time import CHINA
from empire.features.adjustment.contract import ex_reference
from empire.features.market_review.factor_formula import valid_price
from empire.features.market_review.screener import sessions
from empire.features.yuanhang_level1.codec import FIELDS, read_block
from empire.sources.yuanhang_level1 import ASKS, BIDS

SIGNAL = 14 * 3600 + 50 * 60
CLOSE_AUCTION = 14 * 3600 + 57 * 60
RECHECK = CLOSE_AUCTION + 40
CLOSE = 15 * 3600
OPEN = 9 * 3600 + 30 * 60
DEADLINE = 10 * 3600
MORNING_END = OPEN + 600
PATH_CLOCKS = (*range(OPEN + 300, OPEN + 7201, 300), *range(13 * 3600 + 300, SIGNAL + 1, 300))


@dataclass(frozen=True)
class Settings:
    capital: int = 100000
    count: int = 5
    min_amount: int = 50000000
    lag: int = 60
    freshness: int = 15
    sell_minute: int = 35
    depth_pct: int = 25
    commission_bps: Decimal = Decimal('2.5')
    minimum_fee: Decimal = Decimal('5')
    slippage_bps: Decimal = Decimal('2')
    similarity: bool = False
    auction: bool = False
    limit_bps: int = 100
    participation_bps: int = 100
    reaction: int = 10

    def __post_init__(self):
        if self.similarity and self.auction:
            raise ValueError('竞价和原分时学习使用各自的对照方案')
        if not 0 <= self.limit_bps <= 10000 or not 0 < self.participation_bps <= 10000:
            raise ValueError('限价加幅和竞价参与率须在 0 至 10000 基点之间，参与率须为正')
        if not 1 <= self.reaction <= 300:
            raise ValueError('提前卖出响应延迟须为 1 至 300 秒')
        if self.capital <= 0 or self.count <= 0 or self.min_amount < 0:
            raise ValueError('初始资金、入选数量须为正，成交额下限须非负')
        if not 0 < self.lag < CLOSE_AUCTION - SIGNAL or not 0 <= self.freshness < 60:
            raise ValueError('计算延迟须为 1～419 秒，报价容差须为 0～59 秒')
        if not 30 <= self.sell_minute <= 59 or not 1 <= self.depth_pct <= 100:
            raise ValueError('卖出起始分钟须为 30～59，盘口参与率须为 1～100')
        for value in (self.commission_bps, self.minimum_fee, self.slippage_bps):
            if not value.is_finite() or value < 0:
                raise ValueError('费率及滑点须为非负有限数')


@dataclass(frozen=True)
class Quote:
    second: int
    price: int
    volume: int
    amount: int
    bids: tuple
    asks: tuple


@dataclass
class Tape:
    anchors: tuple
    entry: Quote | None
    exits: list[Quote]
    mark: Quote | None
    missing_auction: bool
    path: tuple = ()
    peak: int | None = None
    peak_second: int | None = None
    morning_complete: bool = False
    early_mark: int | None = None
    pre_close: Quote | None = None
    close: Quote | None = None
    path_volume: tuple = ()
    bid_0935: Quote | None = None
    indicative: Quote | None = None
    continuous_end: Quote | None = None
    high_1450: int | None = None
    at_1455: Quote | None = None
    opening: tuple[Quote, ...] = ()


def observed_high(data, midnight):
    """Latest trade prices from 09:30 through 14:50, including the cutoff frame."""
    times, prices, volumes = data[1], data[10], data[13]
    start = bisect_left(times, midnight + OPEN)
    stop = bisect_right(times, midnight + SIGNAL)
    high = max((prices[i] for i in range(start, stop)
                if prices[i] > 0 and prices[i] % 100 == 0 and volumes[i] > 0), default=None)
    return high // 100 if high is not None else None


def intraday(data, midnight):
    """Five-minute as-of samples and a separate, half-open AM outcome window."""
    times, prices, volumes = data[1], data[10], data[13]
    path = []
    for clock in PATH_CLOCKS:
        end = midnight + clock
        i = bisect_right(times, end) - 1
        if (i < 0 or end - times[i] > 60 or prices[i] <= 0
                or prices[i] % 100 or volumes[i] <= 0):
            path = []
            break
        path.append(prices[i] // 100)

    start = bisect_left(times, midnight + OPEN)
    stop = bisect_left(times, midnight + MORNING_END)
    last = midnight + OPEN
    peak = peak_second = None
    gap = 0
    for i in range(start, stop):
        if prices[i] <= 0 or prices[i] % 100 or volumes[i] <= 0:
            continue
        gap = max(gap, times[i] - last)
        last = times[i]
        if peak is None or prices[i] // 100 > peak:
            peak, peak_second = prices[i] // 100, last - midnight
    complete = max(gap, midnight + MORNING_END - last) <= 60
    return tuple(path), peak, peak_second, complete


def unpack(inputs, *, include_opening=False):
    day, code, block, digest, opening, settings, held = inputs
    meta, columns = read_block(block, day)
    if meta['content_hash'] != digest or meta['opening_count'] != opening:
        raise ValueError(f'{day} {code} 五档正文摘要或竞价计数不符')
    midnight = int(datetime.combine(day, time(), CHINA).timestamp())
    data = dict(zip(FIELDS, columns, strict=True))
    times = data[1]

    def at(i):
        def price(key):
            raw = data[key][i]
            return raw // 100 if raw >= 0 and raw % 100 == 0 else -1

        def levels(fields):
            return tuple((price(k), data[k + 1][i]) for k in fields)

        return Quote(times[i] - midnight, price(10), data[13][i], data[19][i],
                     levels(BIDS), levels(ASKS))

    def before(second):
        i = bisect_right(times, midnight + second) - 1
        return at(i) if i >= 0 else None

    def after(second, stop):
        i = bisect_left(times, midnight + second)
        if i < len(times) and times[i] < midnight + stop and times[i] <= midnight + second + settings.freshness:
            return at(i)
        return None

    def closing_print(base):
        # A 15:00 snapshot can still be indicative. Stop at the first change
        # in cumulative shares, including an invalid decrease for uncross to reject.
        first = bisect_left(times, midnight + CLOSE)
        end = bisect_right(times, midnight + CLOSE + settings.freshness)
        if first == end:
            return None
        if base is not None:
            for i in range(first, end):
                if data[13][i] != base.volume:
                    return at(i)
        return at(first)

    anchors = tuple(before(t) for t in (SIGNAL - 1200, SIGNAL - 600, SIGNAL))
    entry = None if settings.auction else after(SIGNAL + settings.lag, CLOSE_AUCTION)
    exits, mark = [], None
    if held and settings.auction:
        start = bisect_left(times, midnight + OPEN)
        stop = bisect_left(times, midnight + DEADLINE)
        exits = [at(i) for i in range(start, stop)]
        mark = exits[-1] if exits else None
    elif held:
        for minute in range(settings.sell_minute, 60):
            quote = after(9 * 3600 + minute * 60, DEADLINE)
            if quote is not None:
                exits.append(quote)
        mark = before(DEADLINE - 1)
    tape = Tape(anchors, entry, exits, mark, opening == 0)
    if include_opening:
        tape.opening = tuple(at(i) for i in range(opening))
    if settings.auction:
        tape.high_1450 = observed_high(data, midnight)
        tape.at_1455 = before(SIGNAL + 300)
        tape.bid_0935 = after(OPEN + 300, DEADLINE)
        tape.indicative = before(RECHECK)
        tape.continuous_end = before(CLOSE_AUCTION - 1)
        tape.pre_close = before(CLOSE - 1)
        tape.close = closing_print(tape.pre_close)
    if settings.similarity or settings.auction:
        tape.path, tape.peak, tape.peak_second, tape.morning_complete = intraday(data, midnight)
        if settings.auction and tape.path:
            tape.path_volume = tuple(data[13][bisect_right(times, midnight + t) - 1] for t in PATH_CLOCKS)
        last = before(MORNING_END - 1)
        if (last and MORNING_END - last.second <= settings.freshness
                and last.price > 0 and last.volume > 0):
            tape.early_mark = last.price
    return code, tape


def calendar(conn, start, end, select_only):
    rows = conn.execute(text('SELECT trade_date,is_trade FROM trade_calendar '
                             'WHERE trade_date BETWEEN :start AND :end ORDER BY trade_date'),
                        dict(start=start, end=end)).all()
    if len(rows) != (end - start).days + 1 or end < start:
        raise ValueError('日期范围无效或交易日历有缺日')
    days = [date.fromisoformat(str(day)) for day, trading in rows if trading]
    if not days:
        raise ValueError('区间内没有交易日')
    if not select_only:
        following = sessions(conn, days[-1], 1, forward=True)
        if not following:
            raise ValueError('无法确定下一交易日')
        days.append(date.fromisoformat(str(following[0])))
    return days


def board(code):
    if code.endswith('.BJ'):
        return 'ALL'
    if code.startswith(('688', '689')):
        return 'STAR'
    if code.startswith('30'):
        return 'CHINEXT'
    return 'MAIN'


def cents(yuan):
    return int((Decimal(str(yuan)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


@dataclass
class Market:
    day: date
    tapes: dict[str, Tape]
    previous: dict
    listings: dict
    seasoned_by: date
    restricted: set
    halts: dict
    actions: dict
    rates: dict
    coverage: dict
    open_prices: dict = field(default_factory=dict)

    def halted(self, code, second):
        return any(start <= second < stop for start, stop in self.halts.get(code, ()))

    def reference(self, code):
        prior = self.previous.get(code)
        if not prior:
            return None
        if code in self.actions:
            prior = ex_reference(prior, *self.actions[code])
        return cents(prior)

    def limits(self, code):
        ref = self.reference(code)
        rate = self.rates['limit_rules', code[-2:], board(code), 'limit_ratio']
        # Round both absolute quotes. At half a fen, rounding the spread
        # before subtraction would put the lower bound one tick too low.
        lower = int((ref * (1 - rate)).to_integral_value(rounding=ROUND_HALF_UP))
        upper = int((ref * (1 + rate)).to_integral_value(rounding=ROUND_HALF_UP))
        return max(1, min(ref - 1, lower)), max(ref + 1, upper)


def restrictions(conn, day):
    blocked = set()
    for table, column, clear in [('security_st_event', 'event_kind', 'removal'),
                                 ('security_listing_event', 'event_type', 'resumed')]:
        rows = conn.execute(text(f'SELECT unified_code,event_date,{column} FROM {table} '
                                 'WHERE event_date<=:day ORDER BY event_date'), dict(day=day))
        last = {}
        for code, stamp, kind in rows:
            # Conflicting events on the same date fail closed.
            if kind != clear or last.get(code) != stamp:
                last[code] = stamp if kind != clear else None
        blocked.update(code for code, stamp in last.items() if stamp)
    return blocked


def suspensions(conn, day):
    midnight = datetime.combine(day, time())
    rows = conn.execute(text(
        'SELECT e.unified_code,e.suspended_at,e.resumed_at FROM suspension_event e '
        'WHERE ((e.suspended_at>=:begin AND e.suspended_at<:stop) '
        'OR (e.resumed_at>:begin AND e.suspended_at<:begin)) '
        'AND EXISTS (SELECT 1 FROM suspension_source_date d WHERE d.unified_code=e.unified_code '
        'AND d.suspended_at=e.suspended_at AND d.resume_key=e.resume_key '
        'AND d.record_key=e.record_key AND d.source_date<=:day)'),
        dict(begin=midnight, stop=midnight + timedelta(days=1), day=day))
    spans = {}
    for code, start, resume in rows:
        first = int((start - midnight).total_seconds())
        # An unknown resumption can only block the event's own day.
        last = int((resume - midnight).total_seconds()) if resume else 86400
        spans.setdefault(code, set()).add((first, last))
    return spans


def load_market(conn, pool, day, held, settings, *, subset=None, previous=None, observe_only=False,
                include_opening=False):
    history = sessions(conn, day, 5)
    if len(history) < 5:
        raise ValueError(f'{day} 缺少连续交易日历')
    if previous is None:
        previous = dict(conn.execute(text(
            'SELECT p.unified_code,p.close FROM yuanhang_daily_price p '
            f'WHERE p.trade_date=:prev AND p.volume_shares>0 AND {valid_price("p")}'),
            dict(prev=history[0])).all())
    params = dict(day=day)
    listings = dict(conn.execute(text(
        'SELECT unified_code,listing_date FROM stock_listing WHERE listing_date<=:day'), params).all())
    actions = {}
    for code, cash, bonus, transfer, rights, price in conn.execute(text(
            'SELECT unified_code,cash_per_share,bonus_ratio,transfer_ratio,rights_ratio,rights_price '
            'FROM yuanhang_corporate_action WHERE ex_date=:day'), params):
        if code in actions:
            raise ValueError(f'{day} {code} 同日多条权息记录待核对')
        actions[code] = (cash, bonus + transfer, rights, price)
    rates = {}
    for *key, number in conn.execute(text(
            'SELECT kind,market,board,parameter_key,number_value FROM trading_rule_value '
            'WHERE effective_start<=:day AND (effective_end IS NULL OR effective_end>=:day) '
            "AND condition_key='ordinary' AND parameter_key IN ('limit_ratio','buy_rate','sell_rate')"), params):
        if tuple(key) in rates:
            raise ValueError(f'{day} 交易规则重叠 {key}')
        rates[tuple(key)] = Decimal(str(number))
    if not observe_only and sum(k[0] == 'limit_rules' for k in rates) != 5:
        raise ValueError(f'{day} 缺少沪深北有效涨跌幅规则')
    daily = 'SELECT unified_code FROM yuanhang_daily_price WHERE trade_date=:day AND volume_shares>0'
    tapes, digest = {}, sha256()
    statement = ('SELECT unified_code,frames,content_hash,opening_count FROM yuanhang_level1_day '
                 'WHERE trade_date=:day')
    if subset is not None:
        statement += ' AND unified_code IN :subset'
        daily += ' AND unified_code IN :subset'
        params['subset'] = sorted(subset)
    sql = text(statement + ' ORDER BY unified_code')
    expected_sql = text(daily)
    if subset is not None:
        sql = sql.bindparams(bindparam('subset', expanding=True))
        expected_sql = expected_sql.bindparams(bindparam('subset', expanding=True))
    expected = set(conn.execute(expected_sql, params).scalars())
    decode = partial(unpack, include_opening=True) if include_opening else unpack
    with conn.execute(sql.execution_options(yield_per=32), params) as rows:
        for batch in batched(rows, 96):
            jobs = []
            for code, block, fingerprint, opening in batch:
                digest.update(code.encode('ascii') + fingerprint)
                jobs.append((day, code, block, fingerprint, opening, settings, code in held))
            tapes.update(pool.map(decode, jobs, chunksize=8))
    coverage = dict(date=day, replay=len(tapes), traded_daily=len(expected),
                    missing_replay=sorted(expected - tapes.keys()), extra_replay=sorted(tapes.keys() - expected),
                    replay_sha256=digest.hexdigest(),
                    missing_auction=sum(t.missing_auction for t in tapes.values()),
                    previous_valid=len(previous), paired_previous=len(previous.keys() & tapes.keys()))
    market = Market(day, tapes, previous, listings, history[-1], restrictions(conn, day),
                    suspensions(conn, day), actions, rates, coverage)
    if settings.similarity:
        market.open_prices = {code: cents(price) for code, price in conn.execute(text(
            'SELECT unified_code,open FROM yuanhang_daily_price WHERE trade_date=:day'), params)}
    return market
