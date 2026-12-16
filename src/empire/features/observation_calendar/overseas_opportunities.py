"""Screen reviewed pairs using closed sessions and published issuer accounts."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import bindparam, text

from empire.core.time import CHINA
from empire.features.calendar.api import read_trade_day_cutoff
from empire.features.us_ai.api import cutoff as us_cutoff
from empire.features.us_ai.api import identity, read_session_minutes

from .overseas import read_overseas
from .overseas_mapping import read_mapping
from .overseas_pair import before_a_close, following_session, market_series
from .overseas_replay import event_study, open_returns, response_days

DAY = timedelta(days=1)
LIMITS = dict(us_gain=2, excess=1, volume=1.2, discount=15, cash=0.5)


def ratio(a, b):
    return float(a / b) if a is not None and b is not None and b > 0 else None


def growth(a, b):
    value = ratio(a, b)
    return round(100 * (value - 1), 10) if value is not None else None


def domestic_metrics(conn, codes, day, calendar):
    series = defaultdict(dict)
    if not codes or not day:
        return {}
    sessions = sorted(d for d, flag in calendar.items() if flag and d <= day)
    if not sessions or sessions[-1] != day:
        return {}
    query = text("""SELECT unified_code,trade_date,open,high,low,close,volume_shares
                    FROM yuanhang_daily_price WHERE unified_code IN :codes AND trade_date BETWEEN :start AND :day
                 """).bindparams(bindparam("codes", expanding=True))
    for code, session, *bar in conn.execute(query, dict(codes=codes, start=sessions[0], day=day)):
        series[code][session] = bar
    actions = defaultdict(set)
    actions_query = text(
        "SELECT unified_code,ex_date FROM yuanhang_corporate_action "
        "WHERE unified_code IN :codes AND ex_date BETWEEN :start AND :day"
    ).bindparams(bindparam("codes", expanding=True))
    for code, ex in conn.execute(actions_query, dict(codes=codes, start=sessions[0], day=day)):
        actions[code].add(ex)
    result = {}
    first = sessions[-21:][0]
    complete = all(first + i * DAY in calendar for i in range((day - first).days + 1))
    for code, bars in series.items():
        prices = market_series(sessions, {d: values[:4] for d, values in bars.items()})
        by_day = {d: bar[4] for d, bar in bars.items() if bar[4] and bar[4] > 0}
        volumes = [by_day[d] for d in sessions[-21:-1] if d in by_day]
        forward = [by_day[d] for d in sessions[-20:] if d in by_day]
        latest = bars.get(day)
        liquid = latest and latest[4] is not None and latest[4] > 0 and prices[day]["valid"]
        result[code] = dict(
            change=prices[day]["change"]
            if liquid and complete and day not in actions[code]
            else None,
            volume=ratio(latest[4], median(volumes))
            if liquid and complete and len(volumes) == 20
            else None,
            valid=bool(liquid),
            ex_date=day in actions[code],
            next_volume=float(median(forward)) * LIMITS["volume"]
            if complete and len(forward) == 20
            else None,
            outcomes=open_returns(prices, by_day, actions[code], calendar),
        )
    return result


def overseas_session(conn, cutoff, calendar, prices):
    days = [d for d in prices["days"] if d <= cutoff]
    end = max(calendar, default=cutoff)
    last = days[-1] if days else None
    target = following_session(last, calendar, end) if last else None
    crowded = bool(
        target and len(days) >= 2 and following_session(days[-2], calendar, end) == target
    )
    # A weekend does not need a new source verification to keep Friday's close.
    weekday = cutoff - max(0, cutoff.weekday() - 4) * DAY
    verified = {}
    if last and last < weekday:
        verified = dict(
            conn.execute(
                text(
                    "SELECT unified_code,verified_through FROM us_ai_price_year WHERE quote_year=:year"
                ),
                {"year": weekday.year},
            ).all()
        )
    moves, closes, drivers = {}, {}, {}
    for row in prices["rows"]:
        values = dict(zip(prices["days"], row["closes"], strict=True))
        valid = {
            d: price
            for d, price in values.items()
            if price and price > 0 and d not in row["warnings"]
        }
        history = {d: growth(valid.get(d), valid.get(prev)) for prev, d in zip(days, days[1:])}
        drivers[row["symbol"]] = dict(
            history=dict(list(history.items())[-252:]),
            five=growth(valid.get(last), valid.get(days[-6])) if len(days) >= 6 else None,
            twenty=growth(valid.get(last), valid.get(days[-21])) if len(days) >= 21 else None,
            closes=[valid.get(d) for d in days[-21:]],
        )
        if last in valid:
            closes[row["symbol"]] = values[last]
        if len(days) < 2 or any(d in row["warnings"] for d in days[-2:]):
            continue
        if last < weekday and (verified.get(identity(row["symbol"])) or date.min) < weekday:
            continue
        moves[row["symbol"]] = history[last]
    return last, target, crowded, moves, closes, drivers, days


def accounts(stock):
    report = stock.get("earnings") or {}
    val = stock.get("valuation") or {}
    discount = growth(val.get("current"), val.get("median"))
    return dict(
        sales=growth(report.get("revenue"), report.get("previous_revenue")),
        profit=growth(report.get("net_profit"), report.get("previous_profit")),
        cash=ratio(report.get("operating_cashflow"), report.get("net_profit")),
        discount=-discount if discount is not None else None,
    )


def trading_signal(pair, metrics, state, benchmark):
    move = pair["us_change"]
    if not pair["commercial"]:
        return "outside", "待归档原文确认该平台的订单、产品应用或供货关系。"
    if state == "stale" or move is None:
        return "missing", "等待两地日历与有效收盘归档齐备。"
    if state == "carried":
        return "outside", "最近美股收盘已对应更早的 A 股交易日，等待新的美股收盘。"
    if move < LIMITS["us_gain"]:
        return "outside", "等待对应美股单日收盘涨幅达到 2%。"
    if state == "overlap":
        return "outside", "多根美股日线对应同一 A 股交易日，等待下一次独立传导。"
    if state == "pending":
        if not metrics.get("valid"):
            return "missing", "等待该股最近交易日的有效价量数据。"
        return "watch", "等目标日 A 股收盘，核对涨幅、相对映射池的超额和成交量。"
    if metrics.get("ex_date"):
        return "missing", "当日有已归档权息事件，等待下一次可比收盘。"
    move_cn, volume = metrics.get("change"), metrics.get("volume")
    if move_cn is None or volume is None or benchmark is None:
        return "missing", "等待有效收盘、前 20 日成交量及映射池对照数据。"
    if (
        move_cn > 0
        and round(move_cn - benchmark, 10) >= LIMITS["excess"]
        and volume >= LIMITS["volume"]
    ):
        return "priority", "复核下一交易日能否保持相对强势，并核对订单进展。"
    return "outside", "响应日未同时满足上涨、跑赢映射池 1 个百分点及放量至 1.2 倍，等下一次传导。"


def fundamental_signal(pair, data, current, report):
    if not pair["commercial"]:
        return "outside", "待核实对应美股平台的订单、产品应用或供货关系。"
    if current and any(
        report[k] is not None and report[k] <= 0
        for k in ("net_profit", "previous_profit", "previous_revenue")
        if k in report
    ):
        return "outside", "本期亏损或同期基数非正，等待可比的正盈利与营收基数。"
    if not current or any(v is None for v in data.values()) or data["discount"] >= 100:
        return "missing", "复核有效收盘、同期正基数、现金流及足够的历史市盈率样本。"
    if min(data["sales"], data["profit"]) <= 0:
        return "outside", "等待营收和归母净利润均同比增长。"
    if data["discount"] < LIMITS["discount"]:
        return "outside", "等待滚动市盈率较自身近三年中位折价至少 15%。"
    if data["cash"] < LIMITS["cash"]:
        return "watch", "经营现金流不足同期归母净利润的一半，等待回款改善。"
    return "priority", "核对该海外业务的收入贡献，以及下一期利润和回款能否延续。"


# The ranking is categorical. Financial quality and short-term confirmation remain inspectable.
STAGES = (
    "confirmed",
    "dual",
    "event",
    "quality",
    "cash",
    "risk",
    "missed",
    "related",
    "outside",
    "missing",
)


def stage(link, financial, state):
    event = link["status"]
    move = link["us_change"]
    if not link["commercial"]:
        return "related"
    if event == "priority":
        return "confirmed"
    if event == "watch":
        return "dual" if financial == "priority" else "event"
    if state in ("closed", "pending") and move is not None and move <= -LIMITS["us_gain"]:
        return "risk"
    if state == "closed" and move is not None and move >= LIMITS["us_gain"] and event == "outside":
        return "missed"
    if financial == "priority":
        return "quality"
    if financial == "watch":
        return "cash"
    if financial == "missing" or event == "missing":
        return "missing"
    return "outside"


def link_order(link):
    move = link["us_change"]
    return (
        not link["commercial"],
        STAGES.index(link["stage"]),
        move is None,
        -(move or 0),
        link["symbol"],
        link["path"],
    )


def screen(mapping, metrics, expected, us_day, target, crowded, moves):
    day = mapping["domestic_day"]
    stocks = mapping["stocks"]
    changes = [m["change"] for m in metrics.values() if m.get("change") is not None]
    benchmark = median(changes) if changes and len(changes) * 2 >= len(stocks) else None
    state = "stale"
    if expected and day == expected and target and any(v is not None for v in moves.values()):
        if target < day:
            state = "carried"
        elif crowded:
            state = "overlap"
        else:
            state = "pending" if target > day else "closed"
    pairs = defaultdict(list)
    for path in mapping["paths"]:
        for symbol, members in path["members"].items():
            for code, evidence in members.items():
                e = max(evidence, key=lambda item: item["commercial"])
                pair = dict(
                    path=path["name"],
                    symbol=symbol,
                    kind=e["kind"],
                    role=e["role"],
                    commercial=e["commercial"],
                    us_change=moves.get(symbol),
                )
                status, trigger = trading_signal(pair, metrics.get(code, {}), state, benchmark)
                pairs[code].append(dict(**pair, status=status, trigger=trigger))
    rows = []
    for code, links in pairs.items():
        stock = stocks[code]
        data = accounts(stock)
        cn = metrics.get(code, {})
        financial, note = fundamental_signal(
            max(links, key=lambda link: link["commercial"]),
            data,
            expected and day == expected and cn.get("valid"),
            stock.get("earnings") or {},
        )
        for link in links:
            link["stage"] = stage(link, financial, state)
        links.sort(key=link_order)
        rows.append(
            dict(code=code, links=links, accounts=data, cn=cn, financial=financial, note=note)
        )
    return dict(
        rows=rows,
        stages=STAGES,
        expected=expected,
        us_day=us_day,
        target=target,
        state=state,
        benchmark=benchmark,
        quotes=len(changes),
        rising=sum(v > 0 for v in changes),
        limits=LIMITS,
    )


def minute_profile(rows, previous):
    if not rows or not previous or any(row[1] is None for row in rows):
        return None
    start_volume, end_volume = rows[-31][2], rows[-1][2]
    if not start_volume or not end_volume or Decimal(end_volume) <= Decimal(start_volume):
        return None
    previous = float(previous)
    prices = [float(row[1]) for row in rows]
    return dict(
        tail=growth(prices[-1], prices[-31]),
        drawdown=growth(prices[-1], max(prices)),
        curve=[round(growth(price, previous), 4) for price in prices],
    )


def session_board(conn, session, mapping, cn, expected, calendar, outcomes):
    us_day, target, crowded, moves, _, drivers, days = session
    responses = response_days(days, calendar, mapping["domestic_day"])
    board = screen(mapping, cn, expected, us_day, target, crowded, moves)
    for row in board["rows"]:
        for link in row["links"]:
            series = drivers[link["symbol"]]["history"]
            link["study"] = event_study(
                series, responses, outcomes.get(row["code"], {}), LIMITS["us_gain"]
            )
    verified = [symbol for symbol, move in moves.items() if move is not None]
    minutes = read_session_minutes(conn, us_day, verified)
    for symbol, driver in drivers.items():
        driver.pop("history")
        driver["change"] = moves.get(symbol)
        driver["minute"] = (
            minute_profile(minutes[symbol], driver["closes"][-2]) if symbol in minutes else None
        )
    board.update(
        drivers=drivers, days=days[-21:], study_start=days[1:][-252:][0] if len(days) > 1 else None
    )
    return board


def read_board(conn, now=None):
    now = now.astimezone(CHINA) if now else datetime.now(CHINA)
    today = now.date()
    closed, _ = read_trade_day_cutoff(conn, now)
    expected = closed.date() if closed else None
    mapping = read_mapping(conn, expected or (today - DAY if now.hour < 15 else today))
    calendar = dict(
        conn.execute(
            text(
                "SELECT trade_date,is_trade FROM trade_calendar WHERE trade_date "
                "BETWEEN :start AND :end"
            ),
            dict(start=today - 450 * DAY, end=today + 25 * DAY),
        ).all()
    )
    day = mapping["domestic_day"]
    cn = domestic_metrics(conn, list(mapping["stocks"]), day, calendar)
    outcomes = {code: row.pop("outcomes") for code, row in cn.items()}
    prices = read_overseas(conn, limit=254)
    current_cutoff = date.fromisoformat(us_cutoff(now))
    review_cutoff = before_a_close(day) if day else current_cutoff
    review = overseas_session(conn, review_cutoff, calendar, prices)
    latest = review
    if current_cutoff > review_cutoff:
        latest = overseas_session(conn, current_cutoff, calendar, prices)
    mapping["board"] = session_board(conn, review, mapping, cn, expected, calendar, outcomes)
    mapping["upcoming"] = None
    us_day, target, _, moves, closes, _, _ = latest
    # A newer close is an input to the next session, never evidence of today's response.
    if (
        day
        and day == expected
        and us_day
        and us_day > review_cutoff
        and target
        and target > day
        and any(v is not None for v in moves.values())
    ):
        mapping["upcoming"] = session_board(conn, latest, mapping, cn, expected, calendar, outcomes)
    mapping["live_context"] = dict(
        archive_day=us_day,
        closes=closes,
        calendar={d.isoformat(): flag for d, flag in calendar.items() if d >= today - 2 * DAY},
    )
    return mapping
