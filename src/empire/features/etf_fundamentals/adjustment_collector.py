"""Complete source units publish atomically, independently of archive completion."""

import asyncio
import json
from functools import partial
from uuid import uuid4

from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.features.etf_fundamentals.adjustment_contract import CONTRACT, DATASET, PROJECT
from empire.features.etf_fundamentals.adjustment_download import AdjustmentDownloads
from empire.features.etf_fundamentals.adjustment_source import ANNOUNCEMENTS
from empire.features.etf_fundamentals.collector import pack_cursor, unpack_cursor
from empire.features.etf_fundamentals.contract import digest
from empire.plugins.collectors.support import (
    publish_with_capacity,
    record_error_safely,
    wait_for_archive,
)


class AdjustmentCollector(AdjustmentDownloads):
    project_id, source, dataset = PROJECT, "ttjj", DATASET
    job_key, capability = PROJECT + "-v1", "collector.ttjj_etf_adjustments"
    url, domains = ANNOUNCEMENTS, ("eastmoney.com", "dfcfw.com")
    referer = "https://fundf10.eastmoney.com/"
    manifest = PluginManifest(
        capability,
        "ETF折算与计价依据",
        requires=(
            "http.fetch",
            "ingest.publish",
            "etf.adjustments.query",
            "archive.confirmation",
            "collection.records",
        ),
        provides=(capability,),
    )

    def __init__(self):
        self.request_retries, self.stats = 2, dict(status="stopped")

    async def start(self, context):
        self.http, self.ingest = context.get("http.fetch"), context.get("ingest.publish")
        self.query, self.confirmation = (
            context.get("etf.adjustments.query"),
            context.get("archive.confirmation"),
        )
        self.records = context.get("collection.records")
        self.stats["status"] = "idle"
        return {self.capability: self}

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(self.job_key))["revision"]

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0, codes=None, start=None, end=None):
        self.stats.update(
            status="planning",
            requests=0,
            response_bytes=0,
            wire_bytes=0,
            collected=0,
            queued_messages=0,
            queued_bytes=0,
            error="",
        )
        stage = "plan"
        try:
            scope = digest(dict(codes=codes, start=start, end=end))
            state = await self.ingest.checkpoint(self.job_key)
            cursor = unpack_cursor(state["cursor"])
            if state["revision"] > baseline_revision and cursor.get("phase") == "complete":
                return state["cursor"]
            if cursor and cursor.get("contract") != CONTRACT:
                raise ValueError("ETF折算断点契约变化，须显式维护")
            if cursor.get("phase") == "complete":
                cursor = {}
            if cursor and cursor.get("scope") != scope:
                raise ValueError("ETF折算未完成断点与请求范围冲突")
            if not cursor:
                units = await self.query.plan(codes=codes, start=start, end=end, fresh=fresh)
                cursor = dict(
                    contract=CONTRACT,
                    scope=scope,
                    phase="fetch",
                    batch=uuid4().hex,
                    units=units,
                    index=0,
                    pages=0,
                    collected=0,
                )
                pack_cursor(cursor)
            self.stats["total_units"] = len(cursor["units"])
            if cursor["phase"] == "fetch":
                async with self.reads(cursor["units"][cursor["index"] :]) as reads:
                    async for _, result in reads:
                        stage = "source_validation"
                        payload, observed = await result.resolve()
                        payload["page"] = cursor["pages"] + 1
                        if len(json.dumps(payload, ensure_ascii=False).encode()) > 1024 * 1024:
                            raise ValueError("ETF折算年度消息超过1MiB")
                        envelope = make_envelope(
                            source=self.source,
                            dataset=DATASET,
                            business_key=payload["code"] + ":" + payload["start"][:4],
                            job_key=self.job_key,
                            batch_id=cursor["batch"],
                            run_id=cursor["batch"],
                            schema_version=CONTRACT,
                            payload=payload,
                        ).model_copy(
                            update=dict(
                                observed_at=observed,
                                available_at=None,
                                source_url=f"https://fundf10.eastmoney.com/fhsp_{payload['code'][:6]}.html",
                            )
                        )
                        following = {
                            **cursor,
                            "index": cursor["index"] + 1,
                            "pages": cursor["pages"] + 1,
                            "collected": cursor["collected"] + len(payload["events"]),
                        }
                        if following["index"] == len(cursor["units"]):
                            following["phase"] = "awaiting_archive"
                        stage = "queue_publish"
                        state = await publish_with_capacity(
                            self.ingest,
                            self.stats,
                            [envelope],
                            job_key=self.job_key,
                            expected_revision=state["revision"],
                            cursor=pack_cursor(following),
                        )
                        cursor = unpack_cursor(state["cursor"])
                        self.stats.update(
                            status="collecting",
                            collected=cursor["collected"],
                            completed_units=cursor["index"],
                            pages=cursor["pages"],
                        )
            if cursor["pages"]:
                stage = "archive_confirmation"
                self.stats["status"] = "awaiting_archive"
                await wait_for_archive(
                    partial(
                        self.confirmation.page_status,
                        self.source,
                        self.job_key,
                        self.project_id,
                        cursor["batch"],
                        cursor["pages"],
                    ),
                    retry_seconds=1,
                )
            cursor = {**cursor, "phase": "complete"}
            await self.ingest.advance_checkpoint(
                job_key=self.job_key,
                expected_revision=state["revision"],
                cursor=pack_cursor(cursor),
            )
            self.stats["status"] = "complete"
            return pack_cursor(cursor)
        except asyncio.CancelledError:
            self.stats["status"] = "paused"
            raise
        except Exception as exc:
            self.stats.update(status="error", error=self.records.sanitize_text(exc))
            if await record_error_safely(
                self.records,
                self.stats,
                self.project_id,
                exc,
                stage=stage,
                unavailable_message="ETF折算错误记录暂不可用",
            ):
                exc.diagnostic_recorded = True
            raise

    async def stop(self):
        self.stats["status"] = "stopped"

    def health(self):
        return dict(self.stats)
