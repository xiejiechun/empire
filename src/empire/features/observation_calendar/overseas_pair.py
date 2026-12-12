"""Build bounded dual-market candle windows from archived sessions and the CN calendar."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import text

from empire.core.time import CHINA
from empire.features.calendar.api import read_trade_day_cutoff
from empire.features.us_ai.api import cutoff as us_cutoff
from empire.features.us_ai.api import identity

from .overseas_mapping import pair_is_current

DAY = timedelta(days=1)


def before_a_close(day):
    """Last eligible US regular session at 14:59:59 Beijing time, including DST."""
    instant = datetime.combine(day, time(14, 59, 59), CHINA)
    return date.fromisoformat(us_cutoff(instant))


def market_series(days, bars):
    result = {}
    previous = None
    for day in sorted(days):
        bar = bars.get(day)
        item = dict(day=day, ohlc=None, change=None, gap=None, session_move=None, valid=False)
        close = None
        if bar:
            values = [float(v) if v is not None else None for v in bar]
            item["ohlc"] = values
            o, h, low, c = values
            if all(v is not None and v > 0 for v in values) and low <= min(o, c) <= max(o, c) <= h:
                item["valid"] = True
                item["session_move"] = 100 * (c / o - 1)
                close = c
                if previous:
                    item["gap"] = 100 * (o / previous - 1)
                    item["change"] = 100 * (c / previous - 1)
        previous = close
        result[day] = item
    return result


def following_session(day, calendar, end):
    target = day + DAY
    while target <= end and calendar.get(target) == 0:
        target += DAY
    if target <= end and calendar.get(target) == 1:
        return target
    return None


def aligned_windows(us, cn, calendar, end):
    same = [
        dict(us=us.get(d), cn=cn.get(d), target=None, paired=d in us and d in cn)
        for d in sorted(us.keys() | cn.keys())
    ]
    groups = defaultdict(list)
    unassigned = []
    pending = []
    cutoff = before_a_close(end)
    for d in us:
        if d > cutoff:
            pending.append(dict(us=us[d], cn=None, target=None, paired=False))
            continue
        target = following_session(d, calendar, end)
        if target is not None:
            groups[target].append(d)
        else:
            unassigned.append(d)
    following = []
    for day, a in cn.items():
        matches = sorted(groups[day])
        if not matches:
            following.append((day, 0, dict(us=None, cn=a, target=day, paired=False)))
        for i, d in enumerate(matches):
            last = i == len(matches) - 1
            following.append(
                (
                    day,
                    i,
                    dict(us=us[d], cn=a if last else None, target=day, paired=len(matches) == 1),
                )
            )
    for d in unassigned:
        following.append((d, 100, dict(us=us[d], cn=None, target=None, paired=False)))
    return dict(
        same=same[-120:],
        pending=pending[-120:],
        following=[row for _, _, row in sorted(following, key=lambda x: x[:2])][-120:],
    )


def pair_window(conn, symbol, code, end=""):
    if not pair_is_current(conn, symbol, code):
        raise ValueError("该美股与 A 股组合缺少已核对的当前关联依据，请刷新映射列表")
    now = datetime.now(CHINA)
    closed, _ = read_trade_day_cutoff(conn, now)
    if not closed:
        return dict(same=[], following=[], pending=[])
    limit = date.fromisoformat(end) if end else now.date()
    last_a = min(limit, closed.date())
    review = conn.scalar(
        text("SELECT MAX(trade_date) FROM yuanhang_daily_price WHERE trade_date<=:day"),
        {"day": last_a},
    )
    if not review:
        return dict(same=[], following=[], pending=[])
    us_limit = min(limit, date.fromisoformat(us_cutoff(now)))
    if review < closed.date():
        us_limit = min(us_limit, review)
    bounds = dict(start=review - timedelta(days=400), end=max(review, us_limit))

    def quotes(table, security):
        rows = conn.execute(
            text(
                f"SELECT trade_date,open,high,low,close FROM {table} "
                "WHERE unified_code=:code AND trade_date BETWEEN :start AND :end"
            ),
            dict(bounds, code=security),
        )
        return {d: values for d, *values in rows}

    calendar = dict(
        conn.execute(
            text(
                "SELECT trade_date,is_trade FROM trade_calendar "
                "WHERE trade_date BETWEEN :start AND :end"
            ),
            bounds,
        ).all()
    )
    us_days = set(
        conn.scalars(
            text(
                "SELECT DISTINCT trade_date FROM us_ai_daily_price "
                "WHERE trade_date BETWEEN :start AND :end"
            ),
            bounds,
        )
    )
    cn_bars = {d: bar for d, bar in quotes("yuanhang_daily_price", code).items() if d <= review}
    us = market_series(
        {d for d in us_days if d <= us_limit}, quotes("us_ai_daily_price", identity(symbol))
    )
    cn = market_series(
        {d for d, flag in calendar.items() if flag and d <= review} | cn_bars.keys(), cn_bars
    )
    result = aligned_windows(us, cn, calendar, review)
    if end:
        result["pending"] = []
    return result
