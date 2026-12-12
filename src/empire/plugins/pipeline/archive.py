from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from itertools import islice
from time import monotonic
from uuid import uuid4

from empire.contracts.data import Envelope, UnsupportedSchema
from empire.contracts.plugin import PluginContext, PluginManifest
from empire.core.identity import safe_project_id
from empire.plugins.infra.collection_state import CollectionState
from empire.plugins.infra.sql_lane import settle
from empire.plugins.pipeline.archive_aggregate import flush_aggregate
from empire.plugins.pipeline.archive_metrics import ArchiveMetrics
from empire.plugins.pipeline.archive_queue import (
    INDEX_STATE,
    SCAN_WINDOW,
    STREAM_PRESSURE,
    TAIL_ID,
    ArchiveIndexFull,
    ArchiveLimits,
    ArchiveQueue,
    stream_number,
)
from empire.plugins.pipeline.archive_units import archive_units
from empire.plugins.pipeline.fingerprints import FingerprintCache


def now() -> str:
    return datetime.now(UTC).isoformat()


class ArchivePlugin:
    manifest = PluginManifest(
        "pipeline.archive", "业务归档",
        requires=("redis.store", "mysql.store", "dataset.catalog", "collection.records"),
        provides=("archive.worker",), description="完整业务数据提交 MySQL 后删除 Redis 临时数据",
    )

    def __init__(self, settings: dict) -> None:
        self.settings = settings
        self.limits = ArchiveLimits.from_settings(settings)
        self.queue = ArchiveQueue(self.limits.index_max_entries)
        self.redis = self.mysql = self.catalog = self.records = None
        self.task = None
        self.stop_event = asyncio.Event()
        self.wake_event = asyncio.Event()
        self.lock = asyncio.Lock()
        self.blocked = False
        self.isolated = {}
        self.isolation_retry = 0
        self.stats = {"status": "stopped", "archived": 0, "errors": 0}
        self.metrics = ArchiveMetrics()
        self.queue_sample_time = monotonic()

    async def start(self, context: PluginContext) -> dict:
        self.redis = context.get("redis.store")
        self.mysql = context.get("mysql.store")
        self.catalog = context.get("dataset.catalog")
        self.metrics.reset({p for c in self.catalog.contributions for p in c.projects.values()})
        self.records = context.get("collection.records")
        self.fingerprints = FingerprintCache(self.redis, self.settings, self.catalog.fingerprint_version)
        self.states = CollectionState(self.mysql, self.redis.prefix)
        self.stop_event = asyncio.Event()
        self.wake_event = asyncio.Event()
        self.blocked = False
        self.isolated.clear()
        self.isolation_retry = 0
        self.stats.update(status="ok", error="")
        self.queue = ArchiveQueue(self.limits.index_max_entries)

        async def run():
            failures = 0
            while not self.stop_event.is_set():
                # Scan/work budgets resume through the same queue cursor. A
                # publication during a turn wakes the next turn; queued work also
                # schedules continuation without waiting for the recovery scan.
                self.wake_event.clear()
                try:
                    await self.flush(retry_failed=False)
                    failures = 0
                    interval = self.settings.get("interval_seconds", 60)
                except Exception as exc:
                    failures += 1
                    interval = min(60, 5 * 2 ** min(failures - 1, 4))
                    self.stats.update(status="blocked" if self.blocked else "degraded", error=str(exc))
                    context.logger.warning("Archive deferred: %s", exc)
                if not self.blocked and not self.stats.get("scan_failed"):
                    interval = min(interval, self.queue.wait_seconds(self.blocked_projects))
                if self.wake_event.is_set() and not failures:
                    await asyncio.sleep(0)
                    continue
                stop = asyncio.create_task(self.stop_event.wait())
                wake = asyncio.create_task(self.wake_event.wait())
                try:
                    await asyncio.wait({stop, wake}, timeout=interval,
                                       return_when=asyncio.FIRST_COMPLETED)
                finally:
                    stop.cancel()
                    wake.cancel()
                    await asyncio.gather(stop, wake, return_exceptions=True)

        self.task = context.spawn(run(), name="archive-loop", critical=True)
        return {"archive.worker": self}

    def request_flush(self):
        """Wake the unified worker after durable queue publication."""
        self.wake_event.set()

    async def acknowledge(self, ids: list[str]) -> None:
        # Valid messages reach here after commit, confirmed equality or stale-version
        # rejection. A fingerprint hit is proof from a prior successful transaction.
        for offset in range(0, len(ids), 500):
            selected = ids[offset:offset + 500]
            owners = {self.queue.ids[ident].project for ident in selected if ident in self.queue.ids}
            project = next(iter(owners)) if len(owners) == 1 else None
            with self.metrics.span(project, 'ack'):
                deleted = await self.redis.client.xdel(self.redis.stream, *selected)
            self.metrics.add(project, acknowledged=len(selected), deleted=deleted)
            self.queue.forget(selected)

    async def _record_invalid(self, ident, raw, envelope, exc, *, schema=False):
        owner = self.catalog.schema_owner(envelope) if schema and envelope else None
        project = safe_project_id(envelope.job_key if envelope else "unknown")
        if owner is not None:
            project = owner
        elif envelope:
            try:
                project = self.catalog.project_id(envelope)
            except UnsupportedSchema:
                pass
        await self.records.add_error(project, stage="archive.schema" if schema else "archive.validate",
            error=str(exc), raw_body=raw,
            metadata={"stream_id": ident, "stream": self.redis.stream},
            record_id=hashlib.sha256(f"{self.redis.stream}:{ident}".encode()).hexdigest())
        if schema:
            if owner is None:
                self.blocked = True
            else:
                if ident not in self.isolated and ident not in self.queue.ids and self.indexed_count >= self.queue.limit:
                    raise ArchiveIndexFull("归档隔离与消息索引达到容量上限；消息保留")
                self.isolated[ident] = owner
            if envelope:
                await self._history(project, envelope.batch_id, "failed", now(), error=str(exc), stable=True)
        else:
            self.stats["errors"] += 1

    @property
    def indexed_count(self):
        return len(self.queue.ids) + sum(ident not in self.queue.ids for ident in self.isolated)

    @property
    def blocked_projects(self):
        return set(self.isolated.values())

    async def indexed_pending(self, source, job_key, batch_id):
        """Use the disposable index only at an exact, fully classified Stream boundary."""
        queue = self.queue
        if queue.cutoff is not None or self.blocked or self.isolated:
            return None
        tail, length = await self.redis.client.eval(INDEX_STATE, 1, self.redis.stream)
        if (self.queue is not queue or self.blocked or self.isolated or queue.cutoff is not None
                or tail != queue.stable_cutoff or length != len(queue.ids)):
            return None
        return (source, job_key, batch_id) in queue.batches

    async def _recheck_isolated(self, force):
        if not self.isolated or (not force and monotonic() < self.isolation_retry):
            return
        self.isolation_retry = monotonic() + 60
        began, size = monotonic(), 0
        # Rotate a bounded ID-only index so a large quarantine cannot starve recovery.
        for ident in list(self.isolated)[:self.limits.scan_max_messages]:
            if size >= self.limits.scan_max_bytes or (monotonic() - began) * 1000 >= self.limits.scan_time_ms:
                break
            project = self.isolated.pop(ident)
            self.isolated[ident] = project
            rows = await self.redis.client.xrange(self.redis.stream, min=ident, max=ident, count=1)
            if not rows:
                self.isolated.pop(ident)
                continue
            size += len(rows[0][1].get("envelope", "").encode())
            envelope = Envelope.model_validate_json(rows[0][1].get("envelope", ""))
            try:
                incremental = self.catalog.incremental(envelope)
            except UnsupportedSchema:
                continue
            self.queue.add(ident, envelope, incremental, self.catalog.project_id(envelope),
                           self.catalog.is_complete(envelope), domains=self.catalog.archive_domains(envelope),
                           batch_independent=self.catalog.mapping(envelope).batch_independent)
            self.isolated.pop(ident)

    async def _scan(self):
        """Advance a bounded window; retain IDs only, not queue-wide payloads."""
        self.blocked = False
        queue, limits = self.queue, self.limits
        scanned = size = 0
        began = monotonic()
        if queue.cutoff is None:
            tail = await self.redis.client.eval(TAIL_ID, 1, self.redis.stream)
            if not tail:
                self.queue = ArchiveQueue(limits.index_max_entries)
                self.stats.update(scan_messages=0, scan_bytes=0, scan_more=False)
                self.blocked = False
                self.isolated.clear()
                return
            if stream_number(tail) < stream_number(queue.cursor):
                self.queue = queue = ArchiveQueue(limits.index_max_entries)
            queue.cutoff = tail
        queue.more_scan = True
        while not self.stop_event.is_set() and scanned < limits.scan_max_messages:
            if scanned and (size >= limits.scan_max_bytes or
                            (monotonic() - began) * 1000 >= limits.scan_time_ms):
                break
            rows, byte_count, oversized, required = await self.redis.client.eval(
                SCAN_WINDOW, 1, self.redis.stream, "(" + queue.cursor, queue.cutoff,
                min(limits.batch_size, limits.scan_max_messages - scanned), limits.scan_max_bytes - size)
            if not rows:
                if oversized:
                    if required > limits.scan_max_bytes:
                        raise ValueError("待归档单消息超过 scan_max_bytes；消息保留，须调整扫描预算")
                    break
                queue.finish_scan()
                break
            size += byte_count
            for ident, pairs in rows:
                raw = dict(zip(pairs[::2], pairs[1::2])).get("envelope", "")
                envelope = None
                try:
                    envelope = self.catalog.archive_envelope(raw)
                    incremental = self.catalog.incremental(envelope)
                except UnsupportedSchema as exc:
                    await self._record_invalid(ident, raw, envelope, exc, schema=True)
                    if self.blocked:
                        raise
                except (ValueError, TypeError) as exc:
                    # A future or damaged envelope may fail current validation before
                    # the catalog can resolve it. Never delete it as ordinary bad data.
                    try:
                        header = json.loads(raw)
                    except (ValueError, TypeError):
                        header = None
                    if isinstance(header, dict) and header.get("schema_version", 1) != 1:
                        error = UnsupportedSchema("未知版本消息无法可靠识别归属；消息保留，归档全局暂停")
                        await self._record_invalid(ident, raw, None, error, schema=True)
                        raise error from None
                    await self._record_invalid(ident, raw, envelope, exc)
                    await self.acknowledge([ident])
                else:
                    if ident not in queue.ids and ident not in self.isolated and self.indexed_count >= queue.limit:
                        raise ArchiveIndexFull("归档隔离与消息索引达到容量上限；消息保留")
                    queue.add(ident, envelope, incremental, self.catalog.project_id(envelope),
                              self.catalog.is_complete(envelope), domains=self.catalog.archive_domains(envelope),
                              batch_independent=self.catalog.mapping(envelope).batch_independent)
                queue.cursor = ident
                scanned += 1
            if stream_number(queue.cursor) >= stream_number(queue.cutoff):
                queue.finish_scan()
                break
            await asyncio.sleep(0)
        if queue.cutoff is None:
            # A publication wake may have been consumed by an earlier quantum of
            # this SAME cutoff. Recheck its successor before going idle, otherwise
            # new tail messages could sleep until the 60-second recovery scan.
            tail = await self.redis.client.eval(TAIL_ID, 1, self.redis.stream)
            queue.more_scan = bool(tail and stream_number(tail) > stream_number(queue.cursor))
        self.blocked = False
        self.stats.update(scan_messages=scanned, scan_bytes=size, scan_more=queue.more_scan,
                          scan_elapsed_ms=round((monotonic() - began) * 1000, 2))

    async def _load_records(self, ids, computation, project):
        records = []
        size = rows = 0
        # At most sixteen inputs on four pure workers; hold capacity through ACK.
        # Aggregate sets keep their existing metadata-only staging path.
        for offset in range(0, len(ids), 16):
            if self.stop_event.is_set():
                return None
            selected = []
            selected_ids = ids[offset:offset + 16]
            with self.metrics.span(project, 'read'):
                async with self.redis.client.pipeline(transaction=False) as pipe:
                    for ident in selected_ids:
                        pipe.xrange(self.redis.stream, min=ident, max=ident, count=1)
                    pages = await pipe.execute()
            for ident, page in zip(selected_ids, pages):
                if not page:
                    self.queue.forget([ident])
                    continue
                raw = page[0][1].get("envelope", "")
                selected.append((ident, raw, self.catalog.archive_envelope(raw)))
            with self.metrics.span(self.catalog.project_id(selected[0][2]) if selected else None, 'normalize'):
                prepared = await computation.enter_async_context(
                    self.catalog.computed([event for _, _, event in selected], 'normalize',
                                          serialized=[raw for _, raw, _ in selected]))
            for (ident, raw, envelope), (value, error) in zip(selected, prepared):
                record = {"id": ident, "envelope": envelope.model_copy(update={"raw_payload": {}})}
                if error:
                    await self._record_invalid(ident, raw, envelope, error)
                    record['invalid'] = str(error)
                else:
                    # Process results include prepared hashes, direct units use
                    # the identical catalog functions at the normal call site.
                    if isinstance(value, dict) and 'normalized' in value and 'hashes' in value:
                        record.update(value)
                        normalized = value['normalized']
                    else:
                        normalized = value
                    incremental = self.catalog.incremental(envelope)
                    record['normalized'] = (normalized if incremental else
                        {key: value for key, value in normalized.items() if key != 'rows'})
                    if incremental:
                        if 'normalized_bytes' not in record:
                            record['normalized_bytes'] = len(json.dumps(normalized, default=str,
                                ensure_ascii=False, separators=(',', ':')).encode())
                        size += record['normalized_bytes']
                        rows += normalized.get('row_count', 0)
                records.append(record)
            # Keep every result of a submitted compute wave. SQL grouping below
            # enforces its own byte/row target; discarding the tail here would
            # normalize those durable messages again on the next turn.
            if selected and self.catalog.incremental(selected[0][2]) and (
                    size >= 4 * 1024 * 1024 or rows >= 10000):
                return records
        return records

    async def _history(self, project: str, batch: str, status: str, started: str,
                       *, processed_count: int | None = None, written_count: int | None = None,
                       error: str = "", stable: bool = False) -> None:
        await self.records.add_archive(project, self._history_record(batch, status, started,
            processed_count=processed_count, written_count=written_count, error=error, stable=stable))

    @staticmethod
    def _history_record(batch, status, started, *, processed_count=None, written_count=None,
                        error='', stable=False):
        record = {
            "id": f"{batch}:{status}" if stable else uuid4().hex,
            "snapshot_id": batch, "status": status, "started_at": started,
            "finished_at": now(), "error": error,
        }
        if processed_count is not None:
            record["processed_count"] = processed_count
        if written_count is not None:
            record["written_count"] = written_count
        return record

    async def _incremental_result(self, envelope, page, status, count=0, error=""):
        value = json.dumps({"batch_id": envelope.batch_id, "page": page, "status": status,
                            "row_count": count, "error_text": error,
                            "observed_at": envelope.observed_at.isoformat(timespec="microseconds")}, ensure_ascii=False)
        await self.redis.client.eval("""
            local raw = redis.call('GET', KEYS[1])
            local new = cjson.decode(ARGV[1])
            if raw then
                local old = cjson.decode(raw)
                if old.batch_id == new.batch_id then
                    if old.status == 'invalid' then return 0 end
                    if new.status ~= 'invalid' and old.page > new.page then return 0 end
                elseif old.observed_at > new.observed_at then return 0 end
            end
            redis.call('SET', KEYS[1], ARGV[1])
            return 1
        """, 1, f"{self.redis.prefix}:archive:progress:{envelope.job_key}", value)

    async def _flush_incremental(self, records, project):
        """Independent business pages archive in order without SQL staging tables."""
        if len(records) == 1:
            contribution = self.catalog.mapping(records[0]['envelope'])
            self.metrics.batch_end(project, 'available' if contribution.batch_independent else 'single_unit')
            return await self._flush_units(records, project)
        group, identities, conflicts, size, rows = [], set(), set(), 0, 0
        for record in records:
            if self.stop_event.is_set():
                return
            envelope = record['envelope']
            contribution = self.catalog.mapping(envelope)
            normalized = record.get('normalized', {})
            conflict_field = contribution.batch_conflict_field
            conflict = normalized.get(conflict_field) if conflict_field else None
            independent = (contribution.batch_independent and not record.get('invalid')
                           and normalized.get('unit') != 'manifest' and (not conflict_field or bool(conflict)))
            namespace, plan = ((record['namespace'], record['plan']) if 'hashes' in record else
                               self.catalog.fingerprint_plan(envelope, record['normalized'])
                               if independent else ('', {}))
            record.update(plan=plan, namespace=namespace)
            count = record.get('normalized', {}).get('row_count', 0)
            byte_count = record.get('normalized_bytes', 0)
            scope = (envelope.dataset, self.catalog.fingerprint_source(envelope))
            reason = ''
            if group:
                if not independent or not group[0]['independent']:
                    reason = 'single_unit'
                elif scope != group[0]['scope']:
                    reason = 'dataset_or_source'
                elif identities.intersection(plan) or conflict in conflicts:
                    reason = 'identity_conflict'
                elif len(group) >= self.limits.unit_batch_size:
                    reason = 'unit_limit'
                elif size + byte_count > 4 * 1024 * 1024:
                    reason = 'byte_limit'
                elif rows + count > 10000:
                    reason = 'row_limit'
            if reason:
                self.metrics.batch_end(project, reason)
                await self._flush_units(group, project)
                group, identities, conflicts, size, rows = [], set(), set(), 0, 0
            record.update(independent=independent, scope=scope)
            group.append(record)
            identities.update(plan)
            if conflict is not None:
                conflicts.add(conflict)
            size += byte_count
            rows += count
        if group and not self.stop_event.is_set():
            reason = ('unit_limit' if len(group) >= self.limits.unit_batch_size else
                      'byte_limit' if size >= 4 * 1024 * 1024 else
                      'row_limit' if rows >= 10000 else 'available')
            self.metrics.batch_end(project, reason)
            await self._flush_units(group, project)

    async def _flush_units(self, records, project):
        if len(records) > 1:
            started = now()
            outcomes = await archive_units(self, records)
            histories = [self._history_record(record['envelope'].event_id, 'complete', started,
                processed_count=outcome['row_count'], written_count=outcome.get('written_count'), stable=True)
                for record, outcome in zip(records, outcomes)]
            await self.records.add_archives(project, histories)
            last = records[-1]
            await self._incremental_result(last['envelope'], last['normalized']['page'], 'complete',
                                           outcomes[-1]['row_count'])
            await self.acknowledge([record['id'] for record in records])
            self.stats['archived'] += len(records)
            self.stats.update(last_success=now())
            return
        for record in records:
            envelope = record["envelope"]
            started = now()
            if record.get("invalid"):
                await self._incremental_result(envelope, 0, "invalid", error=record["invalid"])
                await self._history(project, envelope.event_id, "invalid", started,
                                    error=record["invalid"], stable=True)
                await self.acknowledge([record["id"]])
                continue
            normalized = record["normalized"]
            outcome = (await archive_units(self, [record]))[0] if 'hashes' in record else await self._archive_data(envelope, normalized)
            await self._history(project, envelope.event_id, "complete", started,
                                processed_count=outcome["row_count"],
                                written_count=outcome.get("written_count"), stable=True)
            await self._incremental_result(envelope, normalized["page"], "complete", outcome["row_count"])
            await self.acknowledge([record["id"]])
            self.stats["archived"] += 1
            self.stats.update(last_success=now())

    async def _archive_data(self, envelope, data):
        with self.metrics.span(self.catalog.project_id(envelope), 'plan'):
            namespace, plan = self.catalog.fingerprint_plan(envelope, data)
        return (await archive_units(self, [dict(envelope=envelope, normalized=data,
                                               namespace=namespace, plan=plan)]))[0]

    async def _process_batch(self, batch, current):
        width = self.limits.unit_batch_size if batch.batch_independent else 1
        ids = list(islice(batch.ids, width)) if batch.incremental else list(batch.ids)
        records = None
        computation = AsyncExitStack()
        failed = False
        try:
            if self.blocked or batch.project in self.blocked_projects:
                return None
            records = await self._load_records(ids, computation, batch.project)
            batch.checked = True
            if records:
                if self.blocked or batch.project in self.blocked_projects:
                    return None
                if batch.incremental:
                    await self._flush_incremental(records, batch.project)
                else:
                    await flush_aggregate(self, records, batch.project, current)
            self.stats['last_project'] = batch.project
        except Exception as exc:
            failed = True
            try:
                await self._history(batch.project, batch.key[2], 'failed', now(), error=str(exc))
            except Exception:
                pass
            return exc.with_traceback(None)
        except BaseException:
            self.queue.schedule(batch)
            raise
        finally:
            await computation.aclose()
            records = None
            self.queue.reschedule(batch, failed=failed)
        return None

    async def _run_ready(self):
        failures, current, running = [], {}, {}
        units, began = 0, monotonic()
        try:
            while True:
                within_budget = not units or (monotonic() - began) * 1000 < self.limits.work_time_ms
                while (within_budget and not self.stop_event.is_set() and not self.blocked
                       and units < self.limits.work_max_units and len(running) < 4):
                    projects = self.blocked_projects | {b.project for b in running.values()}
                    domains = set().union(*(b.domains for b in running.values()))
                    batch = self.queue.take(projects, domains)
                    if batch is None:
                        break
                    task = asyncio.create_task(self._process_batch(batch, current))
                    running[task] = batch
                    units += 1
                if not running:
                    break
                done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    del running[task]
                    failure = task.result()
                    if failure is not None:
                        failures.append(failure)
        finally:
            for task in running:
                task.cancel()
            if running:
                try:
                    await settle(asyncio.gather(*running, return_exceptions=True))
                finally:
                    # A task cancelled before its first instruction cannot reschedule itself.
                    for task, batch in running.items():
                        if task.cancelled() and batch.project not in self.queue.delayed:
                            self.queue.schedule(batch)
        return failures, units, began

    async def flush(self, *, retry_failed=True) -> None:
        """One bounded scheduling quantum; remaining work wakes the resident loop."""
        async with self.lock:
            self.stats["scan_failed"] = False
            await self._recheck_isolated(retry_failed)
            index_error = None
            try:
                await self._scan()
            except ArchiveIndexFull as exc:
                # Drain already discovered independent pages to free index slots.
                # Never pretend a truncated stock scan is a completed batch fence.
                index_error = exc.with_traceback(None)
            except Exception:
                self.stats["scan_failed"] = True
                raise
            self.stats.update(self._ready_pressure())
            self.queue_sample_time = monotonic()
            self.queue.recheck(retry_failed=retry_failed)
            failures, units, began = await self._run_ready()
            if index_error and self.indexed_count >= self.queue.limit:
                self.stats["scan_failed"] = True
                failures.append(index_error)
            self.stats.update(pending=await self.redis.client.xlen(self.redis.stream),
                **self._ready_pressure(),
                staging_batches=sum(not b.incremental and not b.complete for b in self.queue.batches.values()),
                indexed_messages=len(self.queue.ids), indexed_batches=len(self.queue.batches),
                ready_projects=sum(p not in self.queue.delayed and p not in self.blocked_projects
                                   for p in self.queue.ready),
                retry_projects=len(self.queue.delayed),
                work_units=units, work_elapsed_ms=round((monotonic() - began) * 1000, 2))
            if self.queue.more_scan or any(p not in self.blocked_projects and p not in self.queue.delayed
                                          for p in self.queue.ready):
                self.wake_event.set()
            if failures:
                self.stats.update(status="degraded", error=str(failures[0]))
                raise failures[0]
            if self.isolated:
                self.stats.update(status="degraded", error="部分项目数据契约不兼容，消息保留等待恢复")
            elif not self.queue.delayed:
                self.stats.update(status="ok", error="")

    def _ready_pressure(self):
        blocked = self.blocked_projects
        ready = [b for b in self.queue.batches.values()
                 if b.project not in blocked and (b.incremental or b.complete) and b.ids]
        return dict(ready_pending=sum(len(b.ids) for b in ready),
                    ready_oldest_ms=min((stream_number(next(iter(b.ids)))[0] for b in ready), default=None))

    async def download_pressure(self):
        stats = self.health()
        if ('ready_pending' in stats and stats['queue_sample_age_seconds'] <= 3
                and not (self.queue.more_scan or stats.get('scan_failed') or self.blocked)):
            return stats
        # A slow transaction can outlive a scan. Measure the unclassified tail
        # without reading its payload into Python or interfering with the worker.
        ready = self._ready_pressure()
        indexed = self.indexed_count
        length, first = await self.redis.client.eval(STREAM_PRESSURE, 1, self.redis.stream, self.queue.cursor)
        if first:
            unread_ms = stream_number(first)[0]
            ready['ready_pending'] += max(1, length - indexed)
            oldest = ready['ready_oldest_ms']
            ready['ready_oldest_ms'] = min(oldest, unread_ms) if oldest is not None else unread_ms
            stats['unscanned_oldest_ms'] = unread_ms
        elif length > indexed:
            # An inconsistent index cannot prove that the remaining stream is staged.
            raise RuntimeError('待归档数量与扫描位置不一致')
        return {**stats, **ready}

    async def stop(self) -> None:
        self.stop_event.set()
        self.wake_event.set()
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        async with self.lock:
            pass
        self.queue = ArchiveQueue(self.limits.index_max_entries)
        self.stats.update(status="stopped", scan_more=False, indexed_messages=0,
                          indexed_batches=0, ready_projects=0, retry_projects=0)
        self.isolated.clear()

    def health(self) -> dict:
        return {**self.stats, "blocked": self.blocked, "blocked_projects": sorted(self.blocked_projects),
                "isolated_messages": len(self.isolated),
                "queue_sample_age_seconds": max(0, monotonic() - self.queue_sample_time)}
