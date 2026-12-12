"""US-listed AI equities and native Yuanhang market identities."""

from datetime import timedelta
from decimal import Decimal

from PySide6.QtCore import QDateTime, QTimeZone

from empire.features.commodity.contract import FIELDS, number

DAILY = "ths-us-ai-daily"
LIVE = "ths-us-ai-live"
DATASET = "yuanhang.us_ai.daily"
PRICE = "us_ai_daily_price"
YEAR = "us_ai_price_year"
LATEST_KEY = "us_ai:latest"
START = "1900-01-01"
MAX_DATES = 60000
NEW_YORK = QTimeZone(b"America/New_York")
PRODUCTS = {
    "NVDA": ("UNQQ", "184", "英伟达"),
    "AMD": ("UNQQ", "184", "超威半导体"),
    "AVGO": ("UNQQ", "184", "博通"),
    "MRVL": ("UNQQ", "184", "迈威尔科技"),
    "MU": ("UNQQ", "184", "美光科技"),
    "MSFT": ("UNQQ", "184", "微软"),
    "AMZN": ("UNQQ", "184", "亚马逊"),
    "GOOGL": ("UNQQ", "184", "谷歌A"),
    "META": ("UNQQ", "184", "Meta"),
    "TSM": ("UNYN", "168", "台积电"),
    "ANET": ("UNYN", "168", "Arista Networks"),
    "VRT": ("UNYN", "168", "维谛技术"),
}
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


def cutoff(observed):
    if observed.utcoffset() is None:
        raise ValueError("美股日线截止时间缺少时区")
    local = QDateTime.fromSecsSinceEpoch(int(observed.timestamp()), NEW_YORK).toPython()
    return (local.date() - timedelta(days=(local.hour, local.minute) < (16, 30))).isoformat()


def daily_values(values):
    opening, high, low, close, volume, amount = [
        number(value, optional=i == 5) for i, value in enumerate(values)
    ]
    if any(Decimal(price) <= 0 for price in (opening, high, low, close)):
        raise ValueError("美股日线开高低收必须为正数")
    if Decimal(volume) < 0 or (amount is not None and Decimal(amount) < 0):
        raise ValueError("美股日线量额不能为负")
    return [opening, high, low, close, volume, amount]
