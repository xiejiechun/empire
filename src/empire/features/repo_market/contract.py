"""Shanghai and Shenzhen exchange repo instruments and annualized percent rates."""

from datetime import timedelta
from decimal import Decimal

from empire.core.time import CHINA
from empire.features.commodity.contract import FIELDS, number

DAILY = "ths-repo-daily"
LIVE = "ths-repo-live"
DATASET = "yuanhang.repo_market.daily"
PRICE = "repo_daily_price"
YEAR = "repo_price_year"
LATEST_KEY = "repo_market:latest"
START = "1900-01-01"
MAX_DATES = 60000
TENORS = (1, 2, 3, 4, 7, 14, 28, 91, 182)
SZ_CODES = ('131810','131811','131800','131809','131801','131802','131803','131805','131806')
PRODUCTS = {f'204{days:03}': ('USHD', '16', f'GC{days:03}') for days in TENORS}
PRODUCTS.update({code: ('USZD', '32', f'Ｒ-{days:03}') for code, days in zip(SZ_CODES, TENORS, strict=True)})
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


def native_identity(code):
    return PRODUCTS[code][0] + code


def identity(code):
    return code + ('.SH' if PRODUCTS[code][0] == 'USHD' else '.SZ')


def cutoff(observed):
    local = observed.astimezone(CHINA)
    return (local.date() - timedelta(days=(local.hour,local.minute) < (16,30))).isoformat()


def daily_values(values):
    rates = [number(v, optional=True) for v in values]
    if any(v is not None and Decimal(v) < 0 for v in rates[4:]):
        raise ValueError('回购成交量额不能为负')
    return rates
