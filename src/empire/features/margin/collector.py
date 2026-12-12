"""Bounded security prefetch; publication precedes independent whole-round archive wait."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from uuid import uuid4

from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.core.time import CHINA
from empire.features.margin.contract import CAPACITY, CONTRACT, DATASET, JOB, PROJECT, digest, pack
from empire.features.margin.source import PAGE, URL, WINDOW, params, parse, transient_query_timeout
from empire.plugins.collection.unit_prefetch import DeferredResponse, prefetch_units
from empire.plugins.collectors.support import (
    publish_with_capacity,
    record_error_safely,
    wait_for_archive,
    wait_for_capacity,
)


class MarginCollector:
    project_id, job_key, source = PROJECT, JOB, "tdx"
    manifest = PluginManifest(
        "collector.tdx_margin",
        "个股融资融券采集",
        requires=(
            "http.fetch",
            "ingest.publish",
            "margin.query",
            "archive.confirmation",
            "collection.records",
        ),
        provides=("collector.tdx_margin",),
        description="普通采集每股最近30条，首次及重新采集核验完整历史",
    )

    def __init__(self):
        self.request_retries = 2
        self.stats = dict(status="stopped", collected=0, requests=0)

    async def start(self, context):
        self.http, self.ingest = context.get("http.fetch"), context.get("ingest.publish")
        self.query, self.confirmation = (
            context.get("margin.query"),
            context.get("archive.confirmation"),
        )
        self.records = context.get("collection.records")
        self.stats["status"] = "idle"
        return {"collector.tdx_margin": self}

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(JOB))["revision"]

    async def fetch(self, code, *, limit=CAPACITY, reservation=None):
        await wait_for_capacity(self.ingest, self.stats)
        observed = datetime.now(UTC)
        through = observed.astimezone(CHINA).date().isoformat()
        response = await self.http.request(
            "POST",
            URL,
            content=json.dumps({"Params": params(code, limit)}).encode(),
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Referer": PAGE,
            },
            allowed_domains=("tdx.com.cn",),
            project_id=PROJECT,
            policy=self.http.response_policy("generic"),
            max_retries=self.request_retries,
            retry_response=transient_query_timeout,
            reservation=reservation,
        )
        self.stats["requests"] += 1

        async def consume():
            try:
                return parse(json.loads(response.content, parse_float=Decimal), through, limit), observed
            except (ValueError, TypeError, KeyError) as exc:
                raw = response.content
                exc.diagnostic_recorded = await record_error_safely(
                    self.records,
                    self.stats,
                    PROJECT,
                    exc,
                    stage="source_validation",
                    unavailable_message="融资融券诊断暂不可用",
                    fields=dict(
                        request_url=URL,
                        status_code=response.status_code,
                        raw_body=raw[:65536],
                        observed_bytes=len(raw),
                        body_sha256=hashlib.sha256(raw).hexdigest(),
                        metadata={"params": params(code, limit), "through": through},
                    ),
                )
                raise

        return DeferredResponse(response, consume)

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0, codes=None):
        stage = "plan"
        try:
            state = await self.ingest.checkpoint(JOB)
            cursor, progressed = state["cursor"], state["revision"] > baseline_revision
            if progressed and cursor.get("phase") == "complete":
                return cursor
            if cursor and cursor.get("contract") != CONTRACT:
                raise ValueError("融资融券断点契约改变，须显式维护")
            if cursor.get("phase") != "awaiting_archive":
                if (fresh and not progressed) or cursor.get("phase") == "complete":
                    cursor = {}
                if cursor.get("frozen_scope"):
                    pool = state["scope_codes"]
                    if len(pool) != cursor["securities"] or digest(pool) != cursor["scope_hash"]:
                        raise ValueError("融资融券本轮证券名单校验失败")
                else:
                    pool = await self.query.securities(codes)
                    if cursor and cursor["scope_hash"] != digest(pool):
                        # Old checkpoints only identify the ordered pool by its hash.
                        # Archived heads can sometimes reconstruct that exact pool.
                        previous = sorted(await self.query.latest_dates())
                        if len(previous) == cursor["securities"] and digest(previous) == cursor["scope_hash"]:
                            pool = previous
                        else:
                            if cursor["pages"]:
                                await wait_for_archive(partial(self.confirmation.page_status, "tdx", JOB,
                                    PROJECT, cursor["batch_id"], cursor["pages"]), retry_seconds=1)
                            fresh = cursor.get("full_history", True)
                            cursor = {}
                if not cursor:
                    cursor = dict(
                        phase="fetch",
                        full_history=fresh,
                        contract=CONTRACT,
                        scope_hash=digest(pool),
                        batch_id=uuid4().hex,
                        index=0,
                        pages=0,
                        collected=0,
                        securities=len(pool),
                        through=datetime.now(CHINA).date().isoformat(),
                    )
                if not cursor.get("frozen_scope"):
                    cursor = {**cursor, "frozen_scope": True}
                    state = await self.ingest.advance_checkpoint(job_key=JOB, expected_revision=state["revision"],
                                                               cursor=cursor, scope_codes=pool)
                self.stats.update(status="collecting", error="", requests=0, total_units=len(pool))
                pending = pool[cursor["index"] :]
                # In-flight checkpoints from earlier releases retain the full snapshot contract.
                anchors = {} if cursor.get("full_history", True) else await self.query.latest_dates()

                async def fetch_unit(code, *, reservation):
                    if code in anchors:
                        recent = await self.fetch(code, limit=WINDOW, reservation=reservation)
                        try:
                            rows, observed = await recent.consume()
                            anchor = anchors[code]
                            if (anchor is None and not rows) or any(row[0] == anchor for row in rows):
                                return rows, observed, True
                        finally:
                            recent.close()
                    full = await self.fetch(code, reservation=reservation)
                    async def consume_full():
                        rows, observed = await full.consume()
                        return rows, observed, False

                    return DeferredResponse(full, consume_full)

                async with prefetch_units(
                    self, pending, fetch_unit, url=URL, domains=("tdx.com.cn",), item_name="证券"
                ) as reads:
                    async for number, read in reads:
                        stage = "source_validation"
                        rows, observed, recent = await read.resolve()
                        code = pending[number]
                        following = {
                            **cursor,
                            "pages": cursor["pages"] + 1,
                            "index": cursor["index"] + 1,
                            "collected": cursor["collected"] + len(rows),
                        }
                        if following["index"] == len(pool):
                            following["phase"] = "awaiting_archive"
                        envelope = make_envelope(
                            source="tdx",
                            dataset=DATASET,
                            business_key=code,
                            job_key=JOB,
                            batch_id=cursor["batch_id"],
                            run_id=cursor["batch_id"],
                            schema_version=CONTRACT,
                            payload=dict(
                                page=following["pages"],
                                code=code,
                                through=observed.astimezone(CHINA).date().isoformat(),
                                rows=pack(rows),
                                **({"recent": True} if recent else {}),
                            ),
                        )
                        envelope = envelope.model_copy(
                            update=dict(observed_at=observed, source_url=PAGE, available_at=None)
                        )
                        stage = "queue_publish"
                        state = await publish_with_capacity(
                            self.ingest,
                            self.stats,
                            [envelope],
                            job_key=JOB,
                            expected_revision=state["revision"],
                            cursor=following,
                        )
                        cursor = state["cursor"]
                        self.stats.update(
                            collected=cursor["collected"],
                            pages=cursor["pages"],
                            completed_units=cursor["index"],
                            current_security=code,
                        )
            stage = "archive_confirmation"
            self.stats.update(status="awaiting_archive", collected=cursor["collected"])
            await wait_for_archive(
                partial(
                    self.confirmation.page_status,
                    "tdx",
                    JOB,
                    PROJECT,
                    cursor["batch_id"],
                    cursor["pages"],
                ),
                retry_seconds=1,
            )
            cursor = {**cursor, "phase": "complete"}
            cursor.pop("frozen_scope", None)
            await self.ingest.advance_checkpoint(
                job_key=JOB, expected_revision=state["revision"], cursor=cursor
            )
            self.stats.update(status="complete", error="", completed_units=cursor["securities"])
            return cursor
        except asyncio.CancelledError:
            self.stats["status"] = "paused"
            raise
        except Exception as exc:
            self.stats.update(status="error", error=self.records.sanitize_text(exc))
            await record_error_safely(
                self.records,
                self.stats,
                PROJECT,
                exc,
                stage=stage,
                unavailable_message="融资融券错误记录暂不可用；失败位置保留",
            )
            raise

    async def stop(self):
        self.stats["status"] = "stopped"

    def health(self):
        return dict(self.stats)
