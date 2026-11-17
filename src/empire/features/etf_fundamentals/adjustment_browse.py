"""Task-owned bounded previews; long evidence is fetched only in a detail."""

import re
from datetime import date

from sqlalchemy import text

from empire.features.etf_fundamentals.adjustment_contract import BASIS_FIELDS, EVENT_FIELDS
from empire.features.etf_fundamentals.contract import day, security
from empire.plugins.infra.query_order import column_fields, ordered_page

VIEWS = {
    "events": ("etf_share_adjustment_event", "effective_date", "event_key", EVENT_FIELDS),
    "basis": ("etf_valuation_basis", "valid_from", "valid_from", BASIS_FIELDS),
    "coverage": (
        "etf_share_event_year",
        "verified_through",
        "event_year",
        (
            "event_year",
            "verified_from",
            "verified_through",
            "row_count",
            "index_count",
            "unresolved_count",
            "contract_version",
            "version_observed_at",
        ),
    ),
}


def public(row):
    return {k: v.isoformat() if isinstance(v, date) else v for k, v in row.items()}


async def browse(
    query, kind="events", code="", start="", end="", after=None, limit=200, order=None
):
    if kind not in VIEWS or code and not re.fullmatch(r"[0-9]{1,6}(?:\.(SH|SZ))?", code):
        raise ValueError("ETF事件预览类型或证券无效")
    first, last = day(start or "2004-12-30"), day(end or "2100-12-31")
    if first > last:
        raise ValueError("ETF事件预览日期倒置")
    table, stamp, key, fields = VIEWS[kind]
    fields = tuple(dict.fromkeys(("unified_code", *fields)))
    fields = tuple(f for f in fields if f not in ("evidence_excerpt", "document_hash"))
    relation = (
        "SELECT "
        + ",".join(fields)
        + ",CONCAT(unified_code,'|',"
        + key
        + ") AS record_key FROM "
        + table
        + " WHERE unified_code LIKE :code AND "
        + stamp
        + " BETWEEN :first AND :last"
    )

    def read(conn):
        rows, cursor = ordered_page(
            conn,
            relation,
            dict(code=code + "%", first=first, last=last),
            fields=column_fields(fields),
            identity=("unified_code", key),
            order=order or dict(field=stamp, direction="desc"),
            after=after,
            limit=limit,
        )
        return dict(rows=[public(r) for r in rows], next=cursor)

    return await query.read(read)


async def detail(query, key, kind="events"):
    if kind not in VIEWS or not isinstance(key, str) or key.count("|") != 1:
        raise ValueError("ETF事件详情身份错误")
    code, identity = key.split("|")
    security(code)
    if len(identity) > 64:
        raise ValueError("ETF事件详情身份超界")
    table, _, field, _ = VIEWS[kind]

    def read(conn):
        row = (
            conn.execute(
                text(
                    "SELECT * FROM "
                    + table
                    + " WHERE unified_code=:code AND "
                    + field
                    + "=:identity"
                ),
                dict(code=code, identity=identity),
            )
            .mappings()
            .first()
        )
        return public(row) if row else None

    return await query.read(read)
