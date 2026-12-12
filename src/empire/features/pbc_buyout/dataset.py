"""Outright reverse repo tenders, one source notice per archival message."""

import re
from datetime import UTC, date, timedelta
from decimal import Decimal

from sqlalchemy import text

from empire.contracts.archive_version import ArchiveVersion
from empire.contracts.business_schema import require_fixed_source
from empire.core.time import mysql_time
from empire.features.pbc_buyout.source import BASE
from empire.plugins.infra.collection_state import confirmed_page

TABLE = "pbc_buyout_tender"
PROJECT = "pbc-buyout-tenders"
JOB = PROJECT + "-v1"
DATASET = "pbc.buyout_tender"
DATASETS = {DATASET}
FINGERPRINT_NAMESPACE = "pbc_buyout_tender_v1"
FINGERPRINT_VERSION = ArchiveVersion(("utc",), observed_index=0)
COLUMNS = (
    "notice_id",
    "notice_url",
    "published_on",
    "operation_on",
    "amount_yi",
    "term_months",
    "term_days",
    "nominal_due_on",
    "announced_due_on",
)


def normalize(envelope):
    p = envelope.raw_payload
    if set(p) != {"page", "row"} or type(p["page"]) is not int or p["page"] < 1:
        raise ValueError("央行买断式消息无效")
    row = p["row"]
    if (
        not isinstance(row, dict)
        or set(row) != set(COLUMNS)
        or not re.fullmatch(r"\d{4}-[1-9]\d*", row["notice_id"])
        or f"{row['notice_id']}:{row['term_months']}" != envelope.business_key
        or not re.fullmatch(re.escape(BASE) + r"\d+/index\.html", row["notice_url"])
        or type(row["term_days"]) is not int
        or not 1 <= row["term_days"] <= 366
        or type(row["term_months"]) is not int
        or not 1 <= row["term_months"] <= 12
        or not re.fullmatch(r"\d{1,12}(\.\d{1,6})?", row["amount_yi"])
        or Decimal(row["amount_yi"]) <= 0
    ):
        raise ValueError("央行买断式公告字段或业务身份无效")
    start = date.fromisoformat(row["operation_on"])
    due = (start + timedelta(days=row["term_days"])).isoformat()
    if (
        row["nominal_due_on"] != due
        or row["announced_due_on"] not in (None, due)
        or date.fromisoformat(row["published_on"]) > start
    ):
        raise ValueError("央行公告日期复核失败")
    return {**p, "row_count": 1}


def canonical_payload(envelope, data):
    return {k: data[k] for k in ("page", "row")}


def fingerprint_plan(envelope, data):
    return FINGERPRINT_NAMESPACE, {
        envelope.business_key: (
            data["row"],
            [envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")],
        )
    }


def fingerprint_subset(data, identities):
    return {
        **data,
        "write_row": f"{data['row']['notice_id']}:{data['row']['term_months']}" in identities,
    }


def write(conn, envelope, data):
    require_fixed_source(TABLE, envelope.source)
    row = data["row"]
    ident = envelope.business_key
    outcome = dict(status="complete", row_count=1, written_count=0, confirmed=[])
    if not data.get("write_row", True):
        return outcome
    observed = mysql_time(envelope.observed_at)
    old = (
        conn.execute(
            text(f"SELECT * FROM {TABLE} WHERE notice_id=:id AND term_months=:months FOR UPDATE"),
            {"id": row["notice_id"], "months": row["term_months"]},
        )
        .mappings()
        .first()
    )
    if old and old["version_observed_at"] > observed:
        return outcome
    outcome["confirmed"] = [ident]
    if old and all(
        (old[k] == Decimal(row[k]) if k == "amount_yi" else str(old[k]) == str(row[k]))
        for k in COLUMNS
    ):
        return outcome
    fields = (*COLUMNS, "version_observed_at")
    sql = f"INSERT INTO {TABLE} ({','.join(fields)}) VALUES ({','.join(':' + k for k in fields)}) "
    conn.execute(
        text(sql + "ON DUPLICATE KEY UPDATE " + ",".join(f"{k}=VALUES({k})" for k in fields[1:])),
        {**row, "version_observed_at": observed},
    )
    outcome["written_count"] = 1
    return outcome


def archive_state(envelope, data, outcome, previous):
    return {**previous, "progress": confirmed_page(envelope, data, previous)}
