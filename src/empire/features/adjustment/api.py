"""Adjusted research windows and daily candles anchored to the latest archived close."""
from bisect import bisect_right
from datetime import date
from decimal import Decimal

from sqlalchemy import text

from .contract import action_groups, calculate
from .inputs import close_prices, events, verified_sessions


def window_returns(conn, code, windows):
    """Read one issuer's corporate actions once, retaining a distinct outcome for each interval."""
    market, ticker = code[-2:], code[:6]
    result = {}
    if not windows:
        return result
    try:
        actions, _ = events(conn, market, ticker)
    except ValueError as exc:
        return {window: (None, str(exc)) for window in windows}
    for start, end in windows:
        try:
            prices, _ = close_prices(conn, market, ticker, start, end)
            if prices[0]['date'] != start.isoformat() or prices[-1]['date'] != end.isoformat():
                result[start, end] = (None, '起点或终点缺少准确报价')
                continue
            bars = calculate(prices, actions)
            value = Decimal(bars[-1]['backward_close']) / Decimal(bars[0]['backward_close']) - 1
            result[start, end] = (float(value * 100), None)
        except ValueError as exc:
            result[start, end] = (None, str(exc))
    return result


def forward_series(prices, actions, sessions):
    days = [p['date'] for p in prices]
    groups = action_groups(actions, days[0], days[-1])
    missing = sorted(set(groups) - set(days))
    first = bisect_right(days, missing[-1]) if missing else 0
    # A missing ex-date blocks the link to earlier prices. All later prices still
    # share the actual last close as their single forward-adjustment anchor.
    verified = calculate(prices[first:], actions)
    candles = {r['date']: [round(float(r['forward_'+key]), 8) for key in ('open','high','low','close')]
               for r in verified}
    raw_days = set(days)
    bars = [[day, *candles[day]] if day in candles else [day, '权息缺口' if day in raw_days else '无归档报价']
            for day in sessions]
    return dict(bars=bars, anchor=days[-1], verified_from=days[first], missing_actions=missing)


def full_forward_history(conn, code, cutoff, *, lower=date(1900, 1, 1)):
    last = conn.scalar(text('SELECT MAX(trade_date) FROM yuanhang_daily_price '
                            'WHERE unified_code=:code AND trade_date<=:cutoff'), dict(code=code, cutoff=cutoff))
    if last is None:
        raise ValueError('此证券尚无归档收盘日线')
    market, ticker = code[-2:], code[:6]
    prices, _, sessions = verified_sessions(conn, market, ticker, lower, last)
    actions, _ = events(conn, market, ticker)
    return forward_series(prices, actions, sessions)
