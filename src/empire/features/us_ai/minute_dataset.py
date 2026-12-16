"""One complete exchange day is the revision and archive unit."""
from datetime import UTC, date

from sqlalchemy import text

from empire.contracts.archive_version import ArchiveVersion
from empire.contracts.business_schema import require_fixed_source
from empire.core.time import mysql_time
from empire.features.us_ai import contract, minutes
from empire.plugins.infra.collection_state import confirmed_page

SOURCE = "ths_yuanhang"
PROJECT = "ths-us-ai-minutes"
DATASET = "yuanhang.us_ai.minutes"
DATASETS = {DATASET}
TABLE = "us_ai_minute_day"
KEYS = {TABLE: ["unified_code", "trade_date"]}
TABLES = {TABLE: {*KEYS[TABLE], "frame_count", "frames", "content_hash", "version_observed_at"}}
FINGERPRINT_NAMESPACE = "yuanhang_us_ai_minutes_v1"
FINGERPRINT_VERSION = ArchiveVersion(("utc",), observed_index=0)


def normalize(envelope):
    p = envelope.raw_payload
    if set(p) != {"code", "day", "rows", "page"} or p["code"] not in contract.PRODUCTS:
        raise ValueError("分时消息字段或证券无效")
    code = contract.identity(p["code"])
    day = date.fromisoformat(p["day"])
    key = f"{code}:{day}"
    if (envelope.source != SOURCE or envelope.job_key != PROJECT + "-v1"
            or envelope.business_key != key or day.isoformat() != p["day"]
            or day < minutes.FIRST or p["day"] > contract.cutoff(envelope.observed_at)
            or type(p["page"]) is not int or p["page"] < 1):
        raise ValueError("分时消息身份或日终范围无效")
    rows = minutes.validate(p["rows"])
    block, digest = minutes.pack(rows)
    return dict(key=key, page=p["page"], unified_code=code, trade_date=day, rows=block,
                row_count=len(rows), content_hash=digest)


def canonical_payload(envelope, data):
    return envelope.raw_payload


def fingerprint_plan(envelope, data):
    observed = envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")
    return FINGERPRINT_NAMESPACE, {data["key"]: ([data["content_hash"].hex()], [observed])}


def fingerprint_subset(data, identities):
    return data


def write(conn, envelope, data):
    require_fixed_source(TABLE, envelope.source)
    version = mysql_time(envelope.observed_at)
    old = conn.execute(text("SELECT content_hash,version_observed_at FROM us_ai_minute_day "
                            "WHERE unified_code=:unified_code AND trade_date=:trade_date FOR UPDATE"),
                       data).first()
    outcome = dict(status="complete", row_count=data["row_count"], written_count=0, confirmed=[])
    if old and old.version_observed_at > version:
        return outcome
    if not old or old.content_hash != data["content_hash"]:
        if old and old.version_observed_at == version:
            raise ValueError("同版本分时数据冲突")
        conn.execute(text(
            "INSERT INTO us_ai_minute_day "
            "(unified_code,trade_date,frame_count,frames,content_hash,version_observed_at) "
            "VALUES (:unified_code,:trade_date,:row_count,:rows,:content_hash,:version) "
            "ON DUPLICATE KEY UPDATE frame_count=:row_count,frames=:rows,"
            "content_hash=:content_hash,version_observed_at=:version"), dict(data, version=version))
        outcome["written_count"] = 1
    outcome["confirmed"] = [data["key"]]
    return outcome


def archive_state(envelope, data, outcome, previous):
    return dict(progress=confirmed_page(envelope, data, previous))
