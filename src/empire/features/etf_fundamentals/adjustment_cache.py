"""Reuse monthly verified documents only with matching SQL and archive proofs."""

import asyncio
from datetime import datetime

from sqlalchemy import text

from empire.core.time import CHINA
from empire.features.etf_fundamentals.adjustment_contract import BASIS_FIELDS, PROJECT
from empire.features.etf_fundamentals.adjustment_dataset import (
    FINGERPRINT_NAMESPACE,
    FINGERPRINT_VERSION,
    read_events,
    record_values,
)
from empire.features.etf_fundamentals.adjustment_source import known_implementation
from empire.plugins.infra.collection_state_unit import decode, unit_path
from empire.plugins.pipeline.fingerprints import FingerprintCache, digest


async def documents(query, code, year):
    def read(conn):
        head = (
            conn.execute(
                text(
                    "SELECT * FROM etf_share_event_year WHERE unified_code=:code AND event_year=:year"
                ),
                dict(code=code, year=year),
            )
            .mappings()
            .first()
        )
        if not head:
            return None
        events = read_events(conn, code, year)
        rows = (
            conn.execute(
                text(
                    "SELECT * FROM etf_valuation_basis WHERE unified_code=:code AND valid_from<=:last AND (valid_to IS NULL OR valid_to>=:first) ORDER BY valid_from LIMIT 33"
                ),
                dict(code=code, last=head["verified_through"], first=head["verified_from"]),
            )
            .mappings()
            .all()
        )
        if len(rows) > 32:
            return None
        basis = [record_values(r, BASIS_FIELDS) for r in rows]
        state = conn.execute(
            text(
                "SELECT JSON_EXTRACT(payload,:path) FROM collection_state WHERE namespace=:ns AND project_id=:project AND source='ttjj'"
            ),
            dict(path=unit_path(code), ns=query.namespace, project=PROJECT),
        ).scalar()
        observed = (
            (decode(state) if state else {}).get("years", {}).get(str(year), {}).get("observed", "")
        )
        payload = dict(
            code=code,
            start=head["verified_from"].isoformat(),
            through=head["verified_through"].isoformat(),
            basis=basis,
            events=events,
            index_hash=head["index_hash"],
            index_count=head["index_count"],
            unresolved_count=head["unresolved_count"],
        )
        # SQL proof validation prevents a corrupt/missing row becoming cached data.
        if (
            head["key_hash"] != digest([e["event_key"] for e in events])
            or head["content_hash"] != digest(events)
            or head["row_count"] != len(events)
        ):
            return None
        return payload, observed

    snapshot = await query.read(read)
    empty = dict(basis={}, events={})
    if not snapshot:
        return empty
    payload, observed = snapshot
    store = query.context.optional("redis.store")
    if store:
        try:
            key = f"{code}:{year}"
            cache = FingerprintCache(store, query.archive_settings, lambda _: FINGERPRINT_VERSION)
            proofs = await asyncio.wait_for(cache.peek(FINGERPRINT_NAMESPACE, "ttjj", [key]), 3)
            proof = proofs.get(key)
            if proof and proof["hash"] == digest(payload):
                stamp = FINGERPRINT_VERSION.key(proof["version"], now=datetime.now(CHINA))[
                    0
                ].isoformat()
                observed = max(observed, stamp)
        except Exception:
            pass  # Optional optimization; SQL remains the conservative fallback.
    if not observed or datetime.fromisoformat(observed).astimezone(CHINA).strftime(
        "%Y-%m"
    ) != datetime.now(CHINA).strftime("%Y-%m"):
        return empty
    return dict(
        basis={r["notice_id"]: r for r in payload["basis"]},
        events={
            r["notice_id"]: r
            for r in payload["events"]
            if r["notice_id"] and (r["status"] == "implemented" or known_implementation(r))
        },
    )
