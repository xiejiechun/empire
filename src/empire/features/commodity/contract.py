"""Fixed members of Yuanhang BBBA and their canonical daily values."""

import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from empire.core.time import CHINA

DAILY = "ths-commodity-daily"
LIVE = "ths-commodity-live"
DATASET = "yuanhang.commodity.daily"
SOURCE = "ths_yuanhang"
PRODUCTS = {
    "HG0W": ("UCXF", "UCX", "纽约铜主连"),
    "GC0W": ("UCXF", "UCX", "纽约金主连"),
    "CL0Y": ("UNXF", "UNX", "美原油连续"),
    "AUUSDO": ("UCMC", "216", "伦敦金现"),
    "AGUSDO": ("UCMC", "216", "伦敦银现"),
    "BRN0Y": ("UCMS", "216", "布伦特原油连续"),
    "WBS0Y": ("UCMS", "216", "轻质原油连续"),
    "ag9999": ("UCFS", "64", "沪银主连"),
    "au9999": ("UCFS", "64", "沪金主连"),
}
LIVE_FIELDS = {
    6: "reference_price",
    7: "open",
    8: "high",
    9: "low",
    10: "latest",
    13: "volume",
    19: "amount",
}
FIELDS = ("open", "high", "low", "close", "volume", "amount")
START = "1900-01-01"
MAX_DATES = 25000
LATEST_KEY = "commodity:latest"
PRICE = "commodity_daily_price"
YEAR = "commodity_price_year"
TABLES = {
    PRICE: {"unified_code", "trade_date", *FIELDS},
    YEAR: {
        "unified_code",
        "quote_year",
        "origin_date",
        "first_date",
        "last_date",
        "row_count",
        "key_hash",
        "content_hash",
        "verified_through",
        "version_observed_at",
    },
}
KEYS = {PRICE: ["unified_code", "trade_date"], YEAR: ["unified_code", "quote_year"]}


def identity(code):
    return PRODUCTS[code][0] + code


def day(value):
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("商品日期格式无效")
    return value


def cutoff(observed):
    if observed.tzinfo is None:
        raise ValueError("商品日K采样缺少时区")
    local = observed.astimezone(CHINA)
    return (local.date() - timedelta(days=1 if local.hour >= 9 else 2)).isoformat()


def number(value, *, optional=False):
    if value is None and optional:
        return None
    try:
        n = Decimal(str(value))
        if not n.is_finite() or abs(n) >= 10**18 or n != n.quantize(Decimal("0.0000000001")):
            raise ValueError("商品数值超出精度范围")
        return format(n.normalize(), "f") if n else "0"
    except InvalidOperation as exc:
        raise ValueError("商品数值缺失或格式无效") from exc


def daily_values(values):
    prices = [number(value, optional=True) for value in values]
    opening, high, low, close, volume, amount = prices
    if high is not None and low is not None and close is not None:
        return prices
    if (
        opening is None
        and high is None
        and low is None
        and close is None
        and volume == "0"
        and amount is None
    ):
        return prices
    raise ValueError("商品日K缺少高、低或收盘价，且不符合来源空行情格式")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
