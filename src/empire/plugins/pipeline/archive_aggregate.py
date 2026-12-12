"""Full-snapshot assembly, version checks and replay under the archive worker lock."""
import json
from datetime import UTC, datetime

from empire.contracts.data import Envelope
from empire.core.time import mysql_time
from empire.plugins.pipeline.archive_queue import TAIL_ID, stream_number


async def _load_rows(worker, records: list[dict]) -> list[dict] | None:
    """Only one validated batch (at most 100,000 rows) enters working memory."""
    selected = {}
    result = []
    for record in records:
        page = record["normalized"].get("page")
        if page is not None:
            selected.setdefault(page, record["id"])
        elif worker.catalog.is_complete(record["envelope"]) and not result:
            result.append(record)
    ids = list(selected.values())
    for offset in range(0, len(ids), 20):
        if worker.stop_event.is_set():
            return None
        async with worker.redis.client.pipeline(transaction=False) as pipe:
            for ident in ids[offset:offset + 20]:
                pipe.xrange(worker.redis.stream, min=ident, max=ident, count=1)
            pages = await pipe.execute()
        for page in pages:
            if not page:
                raise RuntimeError("待归档分页在读取期间消失，保留其余数据等待检查")
            ident, fields = page[0]
            envelope = Envelope.model_validate_json(fields["envelope"])
            result.append({"id": ident, "envelope": envelope.model_copy(update={"raw_payload": {}}),
                           "normalized": worker.catalog.normalize(envelope)})
    return result


async def _abandoned_partial(worker, records: list[dict]) -> bool:
    first = records[0]
    state = await worker.redis.client.hget(
        f"{worker.redis.prefix}:checkpoint:{first['envelope'].job_key}", "cursor"
    )
    try:
        cursor = json.loads(state) if state else {}
        if not isinstance(cursor, dict) or not cursor.get("snapshot_id") or not cursor.get("started_at"):
            return False
        timestamp = datetime.fromisoformat(cursor["started_at"])
        if timestamp.tzinfo is None:
            return False
        started = mysql_time(timestamp)
        namespace = worker.catalog.namespace(first["envelope"])
        worker.catalog.fingerprint_version(namespace).key([
            started.isoformat(timespec="microseconds"), cursor["snapshot_id"]])
    except (ValueError, TypeError, OverflowError):
        # A broken/newer-looking checkpoint is not permission to discard pages.
        return False
    previous = first["normalized"]
    newer = (cursor["snapshot_id"] != previous["snapshot_id"]
             and (started, cursor["snapshot_id"]) > (previous["started_at"], previous["snapshot_id"]))
    if not newer:
        return False
    # The scan has a fixed upper bound. Completion may have arrived after that
    # bound but before the new checkpoint. Check the durable tail before removing
    # any old pages. Once this newer checkpoint exists, CAS prevents the old
    # producer from adding further messages, so this tail view is sufficient.
    tail = await worker.redis.client.eval(TAIL_ID, 1, worker.redis.stream)
    if not tail:
        return True
    # No second unbounded tail scan. Capture the tail AFTER the new checkpoint
    # and wait for the shared scanner to cross that fence before deleting.
    if stream_number(tail) > stream_number(worker.queue.stable_cutoff):
        batch = worker.queue.ids.get(records[0]["id"])
        if batch:
            batch.checked = False
            batch.dirty = True
            worker.queue.dirty.add(batch)
        worker.queue.more_scan = True
        return False
    return True


async def _aggregate_result(worker, envelope, batch: str, status: str,
                            *, count: int = 0, error: str = "", started_at=None) -> None:
    value = json.dumps({
        "snapshot_id": batch, "status": status, "row_count": count,
        "expected_count": count, "error_text": error, "finished_at": datetime.now(UTC).isoformat(),
        "started_at": started_at.isoformat() if started_at else None,
    }, ensure_ascii=False)
    keys = worker.catalog.aggregate_result_keys(envelope, worker.redis.prefix)
    if status == "superseded":
        # A late replay must not replace another run's receipt. The producer
        # advances this cursor atomically with its final stream message.
        await worker.redis.client.eval("""
            local raw = redis.call('HGET', KEYS[1], 'cursor')
            if not raw then return 0 end
            local ok, cursor = pcall(cjson.decode, raw)
            if ok and type(cursor) == 'table' and cursor.phase == 'complete'
                and cursor.snapshot_id == ARGV[1] then
                redis.call('SET', KEYS[2], ARGV[2])
                return 1
            end
            return 0
        """, 2, f"{worker.redis.prefix}:checkpoint:{envelope.job_key}", keys["result"], batch, value)
        return
    if status == "complete" and started_at:
        await worker.redis.client.set(keys["committed"], value)
    await worker.redis.client.set(keys["result"], value)


async def flush_aggregate(worker, records, project, current):
    first = records[0]
    source, batch = first["envelope"].source, first["envelope"].batch_id
    ids = [record["id"] for record in records]
    started = datetime.now(UTC).isoformat()
    invalid = next((record["invalid"] for record in records if "invalid" in record), None)
    keys = worker.catalog.aggregate_result_keys(first["envelope"], worker.redis.prefix)
    saved = await worker.redis.client.get(keys["result"])
    saved_result = worker.catalog.aggregate_invalid_result(first["envelope"], saved)
    if saved_result and saved_result["snapshot_id"] == batch:
        invalid = invalid or saved_result["error_text"]
    if invalid:
        await _aggregate_result(worker, first["envelope"], batch, "invalid", error=invalid)
        await worker._history(project, batch, "invalid", started, error=invalid, stable=True)
        await worker.acknowledge(ids)
        return
    if (not any(worker.catalog.is_complete(record["envelope"]) for record in records)
            and await _abandoned_partial(worker, records)):
        await worker._history(project, batch, "superseded", started,
                              error="重新采集已替代此前未完成的临时进度", stable=True)
        await worker.acknowledge(ids)
        return
    # Only the validated, expiring fingerprint or SQL state can
    # prove a replay. stocks:committed is UI progress, not evidence.
    namespace = worker.catalog.namespace(first["envelope"])
    proof = await worker.fingerprints.get(namespace, worker.catalog.fingerprint_source(first['envelope']), ["current"])
    previous = proof["current"]["version"] if proof else None
    complete = any(worker.catalog.is_complete(record["envelope"]) for record in records)
    has_pages = any("page" in record["normalized"] for record in records)
    if previous is None and (not complete or not has_pages):
        if source not in current:
            state = await worker.mysql.control(worker.states.read_aggregate, worker.catalog, first['envelope'], project)
            current[source] = state.get("version")
        previous = current[source]
    incoming = [first["normalized"]["started_at"].isoformat(timespec="microseconds"), batch]
    if previous and worker.catalog.fingerprint_version(namespace).compare(incoming, previous) <= 0:
        # A cache write can succeed before the completion marker is published.
        # Only the exact confirmed version may restore its own lost receipt.
        replayed = incoming == list(previous)
        if complete and (has_pages or not replayed):
            data = first["normalized"]
            await _aggregate_result(worker, first["envelope"], batch, "complete" if replayed else "superseded",
                                    count=data["expected_count"], started_at=data["started_at"])
        await worker._history(project, batch, "replayed" if replayed
                              else "superseded", started, stable=True)
        await worker.acknowledge(ids)
        return
    try:
        data = worker.catalog.assemble(records, include_rows=False)
    except ValueError as exc:
        await worker.records.add_error(
            project, stage="archive.assemble", error=str(exc),
            raw_body=json.dumps([record["normalized"] for record in records],
                                ensure_ascii=False, default=str),
            metadata={"snapshot_id": batch, "stream_ids": ids},
            record_id=f"batch-{batch}",
        )
        await _aggregate_result(worker, first["envelope"], batch, "invalid", error=str(exc))
        await worker._history(project, batch, "invalid", started, error=str(exc), stable=True)
        await worker.acknowledge(ids)
        worker.stats["errors"] += 1
        return
    if data is None:
        return
    loaded = await _load_rows(worker, records)
    if loaded is None:
        return
    data = worker.catalog.assemble(loaded)
    outcome = await worker._archive_data(first["envelope"], data)
    # Every await after commit may fail: the unchanged stream is safely replayable.
    status = "superseded" if outcome["status"] == "superseded" else "complete"
    await _aggregate_result(worker, first["envelope"], batch, status,
                            count=data["expected_count"], started_at=data["started_at"])
    await worker._history(project, batch, outcome["status"], started,
                          processed_count=outcome["row_count"],
                          written_count=outcome.get("written_count"), stable=True)
    await worker.acknowledge(ids)
    worker.stats["archived"] += len(ids)
    worker.stats.update(last_success=datetime.now(UTC).isoformat())
