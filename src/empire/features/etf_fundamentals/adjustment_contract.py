"""One typed range unit for ETF valuation rules, events and content-bound coverage."""

import re

from empire.features.etf_fundamentals.adjustment_math import (
    converted_baseline,
    decimal_text,
    precise,
)
from empire.features.etf_fundamentals.contract import bounded_text, day, digest, security

DATASET, PROJECT, CONTRACT = "etf.adjustment.range", "ttjj-etf-adjustments", 1
TABLES = ("etf_valuation_basis", "etf_share_adjustment_event", "etf_share_event_year")
BASIS_FIELDS = (
    "valid_from",
    "valid_to",
    "currency",
    "nav_basis_shares",
    "notice_id",
    "announced_date",
    "evidence_url",
    "evidence_excerpt",
    "document_hash",
)
EVENT_FIELDS = (
    "event_key",
    "effective_date",
    "record_date",
    "event_type",
    "status",
    "ratio_new",
    "ratio_old",
    "pre_shares",
    "post_shares",
    "rounding_rule",
    "snapshot_basis",
    "sequence",
    "notice_id",
    "announced_date",
    "evidence_url",
    "evidence_excerpt",
    "document_hash",
)
NUMBERS = {"nav_basis_shares", "ratio_new", "ratio_old", "pre_shares", "post_shares"}


def evidence(record):
    for field, maximum in (("notice_id", 32), ("evidence_url", 2048), ("evidence_excerpt", 4096)):
        bounded_text(record[field], maximum, required=field != "notice_id")
    if not isinstance(record["document_hash"], str) or not re.fullmatch(
        "[0-9a-f]{64}", record["document_hash"]
    ):
        raise ValueError("ETF事件证据摘要无效")
    if not record["evidence_url"].startswith(
        ("http://pdf.dfcfw.com/pdf/H2_", "https://fundf10.eastmoney.com/")
    ):
        raise ValueError("ETF事件证据来源无效")
    if record["announced_date"] is not None:
        day(record["announced_date"])
    for field in NUMBERS & record.keys():
        value = record[field]
        if value is not None and decimal_text(precise(value, positive=True)) != value:
            raise ValueError("ETF事件参数不是规范精确值")


def validate(p):
    if set(p) != {
        "page",
        "code",
        "start",
        "through",
        "basis",
        "events",
        "index_hash",
        "index_count",
        "unresolved_count",
    }:
        raise ValueError("ETF折算消息字段不符")
    security(p["code"])
    first, last = day(p["start"]), day(p["through"])
    if first > last or first[:4] != last[:4] or first != max("2004-12-30", first[:4] + "-01-01"):
        raise ValueError("ETF折算单元须为完整年度前缀")
    if type(p["page"]) is not int or not 1 <= p["page"] <= 750000:
        raise ValueError("ETF折算归档页无效")
    if not isinstance(p["index_hash"], str) or not re.fullmatch("[0-9a-f]{64}", p["index_hash"]):
        raise ValueError("ETF事件索引集合摘要无效")
    for field in ("index_count", "unresolved_count"):
        if type(p[field]) is not int or not 0 <= p[field] <= 10000:
            raise ValueError("ETF事件索引数量超界")
    if (
        not isinstance(p["basis"], list)
        or len(p["basis"]) > 32
        or not isinstance(p["events"], list)
        or len(p["events"]) > 1000
    ):
        raise ValueError("ETF折算正文超过年度上限")
    for r in p["basis"]:
        if set(r) != set(BASIS_FIELDS):
            raise ValueError("ETF计价依据字段不符")
        day(r["valid_from"])
        if r["valid_to"] is not None and day(r["valid_to"]) < r["valid_from"]:
            raise ValueError("ETF计价依据区间倒置")
        if r["currency"] != "CNY" or r["nav_basis_shares"] is None:
            raise ValueError("ETF计价依据未确认人民币每份单位")
        evidence(r)
    if [r["valid_from"] for r in p["basis"]] != sorted({r["valid_from"] for r in p["basis"]}):
        raise ValueError("ETF计价依据重复或乱序")
    for r in p["events"]:
        if set(r) != set(EVENT_FIELDS) or not first <= day(r["effective_date"]) <= last:
            raise ValueError("ETF事件字段或日期不符")
        bounded_text(r["event_key"], 64, required=True)
        if r["record_date"] is not None:
            day(r["record_date"])
        if r["status"] not in ("implemented", "unconfirmed") or r["snapshot_basis"] not in (
            "confirmed",
            "unknown",
        ):
            raise ValueError("ETF事件实施或快照状态无效")
        if type(r["sequence"]) is not int or not 0 <= r["sequence"] <= 31:
            raise ValueError("ETF事件顺序无效")
        if r["event_type"] not in ("split", "consolidation", "cash_dividend", "unsupported"):
            raise ValueError("ETF事件类别无效")
        evidence(r)
        if r["status"] == "implemented":
            converted_baseline(r["pre_shares"] or "1", [r])
    keys = [(r["effective_date"], r["event_key"]) for r in p["events"]]
    if keys != sorted(set(keys)) or len({r["event_key"] for r in p["events"]}) != len(keys):
        raise ValueError("ETF年度事件集合重复或乱序")
    return p


def proof(p):
    return dict(
        verified_from=p["start"],
        verified_through=p["through"],
        row_count=len(p["events"]),
        key_hash=digest([r["event_key"] for r in p["events"]]),
        content_hash=digest(p["events"]),
        index_hash=p["index_hash"],
        index_count=p["index_count"],
        unresolved_count=p["unresolved_count"],
        contract_version=CONTRACT,
    )
