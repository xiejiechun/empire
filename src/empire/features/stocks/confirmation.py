"""Stock snapshot completion protocol; called by the shared confirmation provider."""
import json
from datetime import datetime

from empire.core.time import mysql_time
from empire.features.stocks.publication import read_snapshot_marker
from empire.plugins.infra.collection_state import CollectionState


async def stock_status(mysql, redis, source, job_key, project_id, snapshot_id):
    confirmed = await redis.client.get(f"{redis.prefix}:stocks:committed:{source}")
    value = read_snapshot_marker(confirmed, "complete")
    if value and value["snapshot_id"] == snapshot_id:
        return value
    result = await redis.client.get(f"{redis.prefix}:stocks:result:{source}")
    replaced = read_snapshot_marker(result, "superseded")
    if replaced and replaced["snapshot_id"] == snapshot_id:
        raw = await redis.client.hget(f"{redis.prefix}:checkpoint:{job_key}", "cursor")
        if _matches_completed_cursor(raw, replaced):
            return replaced
    if value is None:
        state = await mysql.control(
            CollectionState(mysql, redis.prefix).read, source, project_id)
        committed = state.get("progress", {})
        if committed.get("snapshot_id") == snapshot_id:
            return committed
    value = read_snapshot_marker(result, "invalid")
    return value if value and value["snapshot_id"] == snapshot_id else None


def _matches_completed_cursor(raw, marker):
    try:
        cursor = json.loads(raw)
        started = datetime.fromisoformat(cursor["started_at"])
        return (started.utcoffset() is not None and mysql_time(started).isoformat() == marker["started_at"]
                and cursor["snapshot_id"] == marker["snapshot_id"] and cursor["phase"] == "complete"
                and cursor["expected_count"] == cursor["collected"] == marker["expected_count"])
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return False
