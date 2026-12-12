"""Identities verified against the three visible Yuanhang index panels."""

from types import SimpleNamespace

from empire.features.commodity.contract import FIELDS, number

DAILY = "ths-world-index-daily"
LIVE = "ths-world-index-live"
DATASET = "yuanhang.world_index.daily"
PRICE = "world_index_daily_price"
YEAR = "world_index_price_year"
LATEST_KEY = "world_index:latest"
START = "1900-01-01"
MAX_DATES = 60000
LIVE_PRODUCTS = {
    # 美洲
    "DJI": ("UFII", "88", "道琼斯工业平均指数"),
    "YM0Y": ("UCTF", "UCT", "迷你道琼斯连续"),
    "IXIC": ("UFII", "88", "纳斯达克综合指数"),
    "SPX": ("UFII", "88", "标准普尔500指数"),
    "IBOV": ("UFII", "88", "圣保罗IBOVESPA指数"),
    "MXX": ("UFII", "88", "墨西哥MXX指数"),
    "GSPTSE": ("UFII", "88", "多伦多股票交易所综合"),
    "XAX": ("UFII", "88", "美国证交所"),
    # 欧非中东
    "FCHI": ("UFII", "88", "法国巴黎CAC40指数"),
    "GDAXI": ("UFII", "88", "德国法兰克福DAX指数"),
    "AEX": ("UFII", "88", "荷兰AEX指数"),
    "RTS": ("UFII", "88", "俄罗斯RTS指数"),
    "BFX": ("UFII", "88", "比利时BFX指数"),
    "MIB": ("UFII", "88", "意大利MIB指数"),
    "ATX": ("UFII", "88", "奥地利ATX指数"),
    "IBEX": ("UFII", "88", "西班牙IBEX35"),
    # 亚太
    "SENSEX": ("UFII", "88", "印度孟买Sensex指数"),
    "NZ50": ("UFII", "88", "新西兰股市NZ50指数"),
    "AORD": ("UFII", "88", "澳大利亚普通股指数"),
    "KS11": ("UFII", "88", "韩国综合指数"),
    "TWII": ("UFII", "88", "台湾加权指数"),
    "NK0W": ("UCMN", "216", "日经225指数主连"),
    "N225": ("UFII", "88", "东京日经225指数"),
    "HSZS": ("UFII", "88", "香港恒生指数"),
}
CHINA_DAILY = {
    "XIN9": ("UFII", "88", "富时中国A50指数"),
    "CN0Y": ("UCMN", "216", "富时A50期货连续"),
    "HSCEI": ("UHKI", "176", "恒生中国企业指数"),
    "HSCCI": ("UHKI", "176", "恒生香港中资企业指数"),
}
PRODUCTS = {**LIVE_PRODUCTS, **CHINA_DAILY}
REGIONS = {
    "大中华": tuple(CHINA_DAILY),
    "美洲": ("DJI", "YM0Y", "IXIC", "SPX", "IBOV", "MXX", "GSPTSE", "XAX"),
    "欧非中东": ("FCHI", "GDAXI", "AEX", "RTS", "BFX", "MIB", "ATX", "IBEX"),
    "亚太": ("SENSEX", "NZ50", "AORD", "KS11", "TWII", "NK0W", "N225", "HSZS"),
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


LIVE_MARKET = SimpleNamespace(
    PRODUCTS=LIVE_PRODUCTS, LIVE=LIVE, LATEST_KEY=LATEST_KEY, identity=identity
)


def region(code):
    return next(area for area, codes in REGIONS.items() if code in codes)


def daily_values(values):
    """Preserve each published field independently, including historical gaps."""
    return [number(value, optional=True) for value in values]
