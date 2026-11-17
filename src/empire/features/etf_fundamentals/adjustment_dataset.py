"""Atomic current event revisions, valuation evidence and annual content proof."""

from datetime import UTC, date

from sqlalchemy import text

from empire.contracts.archive_version import ArchiveVersion
from empire.contracts.business_schema import require_fixed_source
from empire.core.time import mysql_time
from empire.features.etf_fundamentals.adjustment_contract import (
    BASIS_FIELDS,
    CONTRACT,
    DATASET,
    EVENT_FIELDS,
    NUMBERS,
    TABLES,
    proof,
    validate,
)
from empire.features.etf_fundamentals.adjustment_math import decimal_text
from empire.plugins.infra.collection_state import confirmed_page

DATASETS = {DATASET}
FINGERPRINT_NAMESPACE = "etf_adjustments_v1"
FINGERPRINT_VERSION = ArchiveVersion(("utc",), observed_index=0)


def normalize(envelope):
    p = validate(envelope.raw_payload)
    identity = p["code"] + ":" + p["start"][:4]
    if envelope.source != "ttjj" or envelope.business_key != identity:
        raise ValueError("ETF折算来源或消息身份错误")
    return {**p, "identity": identity, "year": int(p["start"][:4]), "row_count": len(p["events"])}


def canonical_payload(envelope, data):
    return {
        k: data[k]
        for k in (
            "page",
            "code",
            "start",
            "through",
            "basis",
            "events",
            "index_hash",
            "index_count",
            "unresolved_count",
        )
    }


def fingerprint_plan(envelope, data):
    payload = canonical_payload(envelope, data)
    payload.pop("page")
    return FINGERPRINT_NAMESPACE, {
        data["identity"]: (
            payload,
            [envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")],
        )
    }


def fingerprint_subset(data, identities):
    return data


def state_unit(data):
    return data["code"]


def record_values(row, fields):
    return {
        k: decimal_text(v)
        if k in NUMBERS and (v := row[k]) is not None
        else v.isoformat()
        if isinstance(v := row[k], date)
        else v
        for k in fields
    }


def read_events(conn, code, year, lock=False):
    rows = (
        conn.execute(
            text(
                "SELECT "
                + ",".join(EVENT_FIELDS)
                + " FROM etf_share_adjustment_event WHERE unified_code=:code AND effective_date BETWEEN :first AND :last ORDER BY effective_date,event_key LIMIT 1001"
                + (" FOR UPDATE" if lock else "")
            ),
            dict(code=code, first=f"{year}-01-01", last=f"{year}-12-31"),
        )
        .mappings()
        .all()
    )
    if len(rows) > 1000:
        raise ValueError("ETF事件年度超过1000条")
    return [record_values(r, EVENT_FIELDS) for r in rows]


def upsert(conn, table, columns, rows, identity):
    if not rows:
        return
    conn.execute(
        text(
            "INSERT INTO "
            + table
            + " ("
            + ",".join(columns)
            + ") VALUES ("
            + ",".join(":" + k for k in columns)
            + ") ON DUPLICATE KEY UPDATE "
            + ",".join(k + "=VALUES(" + k + ")" for k in columns if k not in identity)
        ),
        rows,
    )


def write(conn, envelope, data):
    for table in TABLES:
        require_fixed_source(table, envelope.source)
    code, year = data["code"], data["year"]
    unit = data["archive_state"].get("units", {}).get(code, {})
    owned = unit.get("years", {})
    observed = envelope.observed_at.astimezone(UTC).isoformat(timespec="microseconds")
    outcome = dict(status="complete", row_count=data["row_count"], written_count=0, confirmed=[])
    prior = owned.get(str(year), {})
    if prior.get("observed", "") > observed:
        return outcome
    old = read_events(conn, code, year, True)
    head = (
        conn.execute(
            text(
                "SELECT * FROM etf_share_event_year WHERE unified_code=:code AND event_year=:year FOR UPDATE"
            ),
            dict(code=code, year=year),
        )
        .mappings()
        .first()
    )
    if old and head is None:
        raise ValueError("ETF事件有正文但无完整证明，须显式维护")
    if head and head["version_observed_at"] > mysql_time(envelope.observed_at):
        return outcome
    # A later request cannot silently shorten an already-confirmed annual prefix.
    if head and head["verified_through"].isoformat() > data["through"]:
        return outcome
    before = {r["event_key"]: r for r in old}
    after = {r["event_key"]: r for r in data["events"]}
    removed = [dict(code=code, key=k) for k in before.keys() - after.keys()]
    if removed:
        conn.execute(
            text(
                "DELETE FROM etf_share_adjustment_event WHERE unified_code=:code AND event_key=:key"
            ),
            removed,
        )
    version = mysql_time(envelope.observed_at)
    changed = [
        dict(unified_code=code, **r, version_observed_at=version)
        for k, r in after.items()
        if before.get(k) != r
    ]
    upsert(
        conn,
        TABLES[1],
        ("unified_code", *EVENT_FIELDS, "version_observed_at"),
        changed,
        ("unified_code", "event_key"),
    )
    basis_changes = []
    existing_basis = (
        conn.execute(
            text(
                "SELECT * FROM etf_valuation_basis WHERE unified_code=:code "
                "AND valid_from<=:last AND (valid_to IS NULL OR valid_to>=:first) FOR UPDATE"
            ),
            dict(code=code, first=data["start"], last=data["through"]),
        )
        .mappings()
        .all()
    )
    wanted_basis = {b["valid_from"] for b in data["basis"]}
    withdrawn = [
        dict(code=code, first=r["valid_from"])
        for r in existing_basis
        if r["valid_from"].isoformat() not in wanted_basis and r["version_observed_at"] <= version
    ]
    if withdrawn:
        conn.execute(
            text("DELETE FROM etf_valuation_basis WHERE unified_code=:code AND valid_from=:first"),
            withdrawn,
        )
    reset = bool(withdrawn) or prior.get("observed") == observed and prior.get("reset", False)
    for basis in data["basis"]:
        stored = (
            conn.execute(
                text(
                    "SELECT * FROM etf_valuation_basis WHERE unified_code=:code AND valid_from=:first FOR UPDATE"
                ),
                dict(code=code, first=basis["valid_from"]),
            )
            .mappings()
            .first()
        )
        if stored and stored["version_observed_at"] > version:
            continue
        if stored is None or record_values(stored, BASIS_FIELDS) != basis:
            basis_changes.append(dict(unified_code=code, **basis, version_observed_at=version))
            reset |= stored is not None
    upsert(
        conn,
        TABLES[0],
        ("unified_code", *BASIS_FIELDS, "version_observed_at"),
        basis_changes,
        ("unified_code", "valid_from"),
    )
    expected = proof(data)
    same = head and all(
        (v.isoformat() if isinstance(v := head[k], date) else v) == n for k, n in expected.items()
    )
    if not same:
        upsert(
            conn,
            TABLES[2],
            ("unified_code", "event_year", *expected, "version_observed_at"),
            [dict(unified_code=code, event_year=year, **expected, version_observed_at=version)],
            ("unified_code", "event_year"),
        )
    return {
        **outcome,
        "confirmed": [data["identity"]],
        "reset_fingerprints": reset,
        "written_count": len(changed)
        + len(removed)
        + len(basis_changes)
        + len(withdrawn)
        + int(not same),
        "unit": {
            **unit,
            "years": {
                **owned,
                str(year): dict(
                    observed=observed,
                    through=data["through"],
                    basis_checked={b["notice_id"]: observed for b in data["basis"]},
                    reset=reset,
                ),
            },
        },
    }


def archive_state(envelope, data, outcome, previous):
    if not outcome["confirmed"]:
        return previous
    return dict(
        contract_version=CONTRACT,
        units={**previous.get("units", {}), data["code"]: outcome["unit"]},
        progress=confirmed_page(envelope, data, previous),
    )
