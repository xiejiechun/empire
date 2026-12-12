"""Archive one validated weekly edition, keeping the source order and duplicate rows."""

import hashlib
import json
from datetime import UTC, date, timedelta

from sqlalchemy import text

from empire.contracts.archive_version import ArchiveVersion
from empire.contracts.business_schema import require_fixed_source
from empire.core.time import mysql_time
from empire.plugins.infra.collection_state import confirmed_page

PROJECT = "fx678-calendar"
JOB = PROJECT + "-v1"
DATASET = "fx678.calendar_week"
DATASETS = {DATASET}
TABLE = "fx678_calendar_event"
WEEKS = "fx678_calendar_week"
ACTIVE = f"FROM {TABLE} e JOIN {WEEKS} w ON e.week_start=w.week_start AND e.row_no<=w.row_count"
FINGERPRINT_NAMESPACE = "fx678_calendar_week_v1"
FINGERPRINT_VERSION = ArchiveVersion(("utc",), observed_index=0)
COLUMNS = (
    "category",
    "event_date",
    "clock",
    "region",
    "title",
    "period",
    "unit",
    "indicator_id",
    "importance",
    "previous",
    "unrevised",
    "forecast",
    "actual",
    "location",
)


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def normalize(envelope):
    payload = envelope.raw_payload
    week = date.fromisoformat(envelope.business_key)
    if (
        week.weekday()
        or set(payload) != {"rows", "page"}
        or type(payload["page"]) is not int
        or payload["page"] < 1
    ):
        raise ValueError("周历消息身份或页号错误")
    rows = payload["rows"]
    if not isinstance(rows, list) or len(rows) > 10000:
        raise ValueError("周历记录数无效")
    for r in rows:
        if (
            set(r) - set(COLUMNS)
            or (not r.get("title") and r.get("category") != "data")
            or r.get("category") not in ("data", "event", "holiday")
        ):
            raise ValueError("周历记录字段无效")
        if r["category"] == "holiday" and r["event_date"] is not None:
            raise ValueError("假期周报缺少逐日日期")
        if r["category"] != "holiday" and not week <= date.fromisoformat(
            r["event_date"]
        ) <= week + timedelta(days=6):
            raise ValueError("记录日期超出当周")
        if r["category"] == "data" and not r.get("indicator_id", "").isdigit():
            raise ValueError("指标身份缺失")
    return {**payload, "row_count": len(rows)}


def canonical_payload(envelope, data):
    return {"rows": data["rows"], "page": data["page"]}


def fingerprint_plan(envelope, data):
    return FINGERPRINT_NAMESPACE, {
        envelope.business_key: (
            data["rows"],
            [envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")],
        )
    }


def fingerprint_subset(data, identities):
    return {**data, "write_week": bool(identities)}


def write(conn, envelope, data):
    require_fixed_source(TABLE, envelope.source)
    week = envelope.business_key
    observed = mysql_time(envelope.observed_at)
    outcome = dict(status="complete", row_count=data["row_count"], written_count=0, confirmed=[])
    if not data.get("write_week", True):
        return outcome
    old = conn.execute(
        text(
            f"SELECT content_hash,row_count,version_observed_at FROM {WEEKS} "
            "WHERE week_start=:week FOR UPDATE"
        ),
        {"week": week},
    ).first()
    if old and old.version_observed_at > observed:
        return outcome
    checksum = digest(data["rows"])
    outcome["confirmed"] = [week]
    stored = dict(
        conn.execute(
            text(f"SELECT row_no,row_hash FROM {TABLE} WHERE week_start=:week"), {"week": week}
        ).all()
    )
    changed = []
    for n, row in enumerate(data["rows"], 1):
        row_hash = digest(row)
        if stored.get(n) != row_hash:
            changed.append(
                dict(
                    week_start=week, row_no=n, row_hash=row_hash, **{k: row.get(k) for k in COLUMNS}
                )
            )
    if not changed and old and old.content_hash == checksum and old.row_count == data["row_count"]:
        return outcome
    if changed:
        fields = ("week_start", "row_no", "row_hash", *COLUMNS)
        conn.execute(
            text(
                f"INSERT INTO {TABLE} ("
                + ",".join(f"`{k}`" for k in fields)
                + ") VALUES ("
                + ",".join(":" + k for k in fields)
                + ") ON DUPLICATE KEY UPDATE "
                + ",".join(f"`{k}`=VALUES(`{k}`)" for k in fields[2:])
            ),
            changed,
        )
    conn.execute(
        text(
            f"INSERT INTO {WEEKS} (week_start,row_count,content_hash,version_observed_at) "
            "VALUES (:week,:count,:checksum,:observed) ON DUPLICATE KEY UPDATE "
            "row_count=VALUES(row_count),content_hash=VALUES(content_hash),"
            "version_observed_at=VALUES(version_observed_at)"
        ),
        dict(week=week, count=data["row_count"], checksum=checksum, observed=observed),
    )
    outcome["written_count"] = len(changed) + 1
    return outcome


def archive_state(envelope, data, outcome, previous):
    return {**previous, "progress": confirmed_page(envelope, data, previous)}
