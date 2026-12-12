"""Read bounded daily and historical event windows for the overseas AI observation page."""

from sqlalchemy import text

from empire.features.us_ai.api import PRODUCTS, identity

SEGMENTS = {
    "芯片与互连": ("NVDA", "AMD", "AVGO", "MRVL"),
    "代工与存储": ("TSM", "MU"),
    "网络与机房": ("ANET", "VRT"),
    "云与资本开支": ("MSFT", "AMZN", "GOOGL", "META"),
}


def read_overseas(conn, *, limit=60):
    if limit not in (60, 254):
        raise ValueError("美股观察窗口无效")
    members = [(segment, symbol) for segment, symbols in SEGMENTS.items() for symbol in symbols]
    # Bounded security/date ranges, including a baseline for the event window.
    branches = [
        f"SELECT * FROM (SELECT unified_code,trade_date,open,high,low,close FROM us_ai_daily_price "
        f"WHERE unified_code=:code{i} ORDER BY trade_date DESC LIMIT {limit}) AS recent{i}"
        for i in range(len(members))
    ]
    prices = conn.execute(text(" UNION ALL ".join(branches)), {
        f"code{i}": identity(symbol) for i, (_, symbol) in enumerate(members)
    }).mappings().all()
    days = sorted({row["trade_date"] for row in prices})[-limit:]
    lookup = {(row["unified_code"], row["trade_date"]): row for row in prices}
    rows = []
    for segment, symbol in members:
        code = identity(symbol)
        bars = [lookup.get((code, day)) for day in days]
        warnings = [bar["trade_date"] for bar in bars if bar is not None and
                    not (bar["low"] <= bar["open"] <= bar["high"] and
                         bar["low"] <= bar["close"] <= bar["high"])]
        rows.append(dict(symbol=symbol, name=PRODUCTS[symbol][2], segment=segment,
                         unified_code=code, closes=[bar["close"] if bar else None for bar in bars],
                         warnings=warnings))
    return dict(days=days, rows=rows)
