"""Archive one instrument/year window against the existing confirmed date set."""

from datetime import UTC

from sqlalchemy import text

from empire.contracts.archive_version import ArchiveVersion
from empire.contracts.business_schema import require_fixed_source
from empire.core.time import mysql_time
from empire.features.commodity import contract
from empire.features.commodity.contract import (
    DATASET,
    FIELDS,
    KEYS,
    SOURCE,
    TABLES,
    cutoff,
    day,
    digest,
)
from empire.plugins.infra.collection_state import confirmed_page

DATASETS = {DATASET}
FINGERPRINT_NAMESPACE = "yuanhang_commodity_daily_v1"
FINGERPRINT_VERSION = ArchiveVersion(("utc",), observed_index=0)
__all__ = ["KEYS", "TABLES"]


def normalize(envelope, *, market=contract):
    p = envelope.raw_payload
    if set(p) != {"code", "page", "start", "through", "origin", "rows"}:
        raise ValueError("商品日K消息字段无效")
    code = market.identity(p["code"])
    first, last, origin = map(day, (p["start"], p["through"], p["origin"]))
    key = f"{code}:{first[:4]}"
    if (
        envelope.job_key != market.DAILY + "-v1"
        or envelope.source != SOURCE
        or envelope.business_key != key
        or type(p["page"]) is not int
        or p["page"] < 1
        or first[:4] != last[:4]
        or not origin <= first <= last <= getattr(market, 'cutoff', cutoff)(envelope.observed_at)
    ):
        raise ValueError("商品日K区间、身份或收盘边界无效")
    rows = p["rows"]
    if not isinstance(rows, list) or len(rows) > 366:
        raise ValueError("商品日K集合无效")
    previous = ""
    for r in rows:
        if (
            not isinstance(r, list)
            or len(r) != 7
            or not first <= day(r[0]) <= last
            or r[0] <= previous
            or market.daily_values(r[1:]) != r[1:]
        ):
            raise ValueError("商品日K日期、价格或顺序无效")
        previous = r[0]
    return {**p, "key": key, "year": int(first[:4]), "unified_code": code, "row_count": len(rows)}


def canonical_payload(envelope, data):
    return {k: data[k] for k in envelope.raw_payload}


def fingerprint_plan(envelope, data, *, namespace=FINGERPRINT_NAMESPACE):
    return namespace, {
        data["key"]: (
            [data[k] for k in ("start", "through", "origin", "rows")],
            [envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")],
        )
    }


def fingerprint_subset(data, identities):
    return data


def sql_rows(conn, code, year, *, market=contract):
    rows = conn.execute(
        text(
            f"SELECT trade_date,open,high,low,close,volume,amount FROM {market.PRICE} "
            "WHERE unified_code=:code AND trade_date BETWEEN :first AND :last ORDER BY trade_date"
        ),
        dict(code=code, first=f"{year}-01-01", last=f"{year}-12-31"),
    )
    return [[r[0].isoformat(), *market.daily_values(r[1:])] for r in rows]


def write(conn, envelope, data, *, market=contract):
    for t in (market.PRICE, market.YEAR):
        require_fixed_source(t, envelope.source)
    code, year = data["unified_code"], data["year"]
    observed = envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")
    outcome = dict(status="complete", row_count=data["row_count"], written_count=0, confirmed=[])
    head = (
        conn.execute(
            text(
                f"SELECT * FROM {market.YEAR} WHERE unified_code=:code AND quote_year=:year FOR UPDATE"
            ),
            dict(code=code, year=year),
        )
        .mappings()
        .first()
    )
    if (
        observed < data["archive_state"].get("versions", {}).get(data["key"], "")
        or head
        and mysql_time(envelope.observed_at) < head["version_observed_at"]
    ):
        return outcome
    old = {r[0]: r for r in sql_rows(conn, code, year, market=market)}
    incoming = {r[0]: r for r in data["rows"]}
    if any(d not in incoming for d in old if data["start"] <= d <= data["through"]):
        raise ValueError("商品来源遗漏已归档日期，保留原值和待核验消息")
    changed = [
        dict(code=code, day=d, **dict(zip(FIELDS, r[1:], strict=True)))
        for d, r in incoming.items()
        if old.get(d) != r
    ]
    if changed:
        conn.execute(
            text(
                f"INSERT INTO {market.PRICE}(unified_code,trade_date,open,high,low,close,volume,amount) "
                "VALUES(:code,:day,:open,:high,:low,:close,:volume,:amount) ON DUPLICATE KEY UPDATE "
                + ",".join(f"{k}=VALUES({k})" for k in FIELDS)
            ),
            changed,
        )
    old.update(incoming)
    dates = sorted(old)
    # A quiet weekend does not advance the factual source horizon. A complete
    # past year does prove its calendar boundary, even if its last days are empty.
    boundary = data["through"] if data["through"].endswith("-12-31") or not dates else dates[-1]
    through = max(boundary, head["verified_through"].isoformat() if head else "")
    proof = dict(
        origin_date=data["origin"],
        row_count=len(dates),
        first_date=dates[0] if dates else None,
        last_date=dates[-1] if dates else None,
        verified_through=through,
        key_hash=digest(dates),
        content_hash=digest([old[d] for d in dates]),
    )
    if head and head["origin_date"].isoformat() < proof["origin_date"]:
        proof["origin_date"] = head["origin_date"].isoformat()
    update = not head or any(
        (v.isoformat() if hasattr(v := head[k], "isoformat") else v) != value
        for k, value in proof.items()
    )
    if update:
        fields = ("unified_code", "quote_year", *proof, "version_observed_at")
        conn.execute(
            text(
                f"INSERT INTO {market.YEAR} ("
                + ",".join(fields)
                + ") VALUES ("
                + ",".join(":" + k for k in fields)
                + ") ON DUPLICATE KEY UPDATE "
                + ",".join(f"{k}=VALUES({k})" for k in fields[2:])
            ),
            dict(
                unified_code=code,
                quote_year=year,
                **proof,
                version_observed_at=mysql_time(envelope.observed_at),
            ),
        )
    return {**outcome, "written_count": len(changed) + int(update), "confirmed": [data["key"]]}


def archive_state(envelope, data, outcome, previous):
    if not outcome["confirmed"]:
        return previous
    versions = dict(previous.get("versions", {}))
    versions[data["key"]] = envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")
    return dict(versions=versions, progress=confirmed_page(envelope, data, previous))

