"""Read each mixed directory page, then fetch only selected outright tender details."""

from datetime import UTC, datetime
from functools import partial
from uuid import uuid4

from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.core.time import CHINA
from empire.features.pbc_buyout.dataset import DATASET, JOB, PROJECT
from empire.features.pbc_buyout.source import START, identity, page, parse_notice
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.plugins.collectors.support import (
    publish_with_capacity,
    record_error_safely,
    wait_for_archive,
)

DOMAINS = ("pbc.gov.cn",)


class BuyoutCollector:
    manifest = PluginManifest(
        "collector.pbc_buyout",
        "央行买断式逆回购招标公告",
        requires=(
            "http.fetch",
            "ingest.publish",
            "archive.confirmation",
            "pbc_buyout.query",
            "collection.records",
        ),
        provides=("collector.pbc_buyout",),
    )
    source, project_id, job_key = "pbc", PROJECT, JOB

    def __init__(self):
        self.request_retries = 2
        self.stats = {"status": "stopped", "unit_name": "份公告"}

    async def start(self, context):
        self.http = context.get("http.fetch")
        self.ingest = context.get("ingest.publish")
        self.records = context.get("collection.records")
        self.query = context.get("pbc_buyout.query")
        self.confirmation = context.get("archive.confirmation")
        self.stats["status"] = "idle"
        return {"collector.pbc_buyout": self}

    async def parsed(self, url, parse, reservation=None):
        response = await self.http.request(
            "GET",
            url,
            allowed_domains=DOMAINS,
            project_id=PROJECT,
            policy=self.http.response_policy("generic"),
            max_retries=self.request_retries,
            reservation=reservation,
        )
        try:
            if len(response.content) > 262144:
                raise ValueError("央行公告网页超出256KiB来源结构上限")
            return parse(response.content)
        except (ValueError, KeyError) as exc:
            exc.diagnostic_recorded = await record_error_safely(
                self.records,
                self.stats,
                PROJECT,
                exc,
                stage="source_validation",
                unavailable_message="公告错误样本暂不可用",
                fields=dict(
                    raw_body=response.content, request_url=url, status_code=response.status_code
                ),
            )
            raise
        finally:
            response.close()

    async def directory(self):
        url, number, expected = START, 1, None
        links, targets = set(), {}
        while url:
            total, items, url = await self.parsed(url, partial(page, number=number))
            if expected is not None and total != expected:
                raise ValueError("央行栏目分页期间总量改变")
            expected = total
            for link, title in items:
                if link in links:
                    raise ValueError("央行栏目跨页重复")
                links.add(link)
                key = identity(title)
                if key:
                    if key in targets:
                        raise ValueError("央行买断式招标公告编号重复")
                    targets[key] = (link, title)
            number += 1
        if len(links) != expected:
            raise ValueError("央行栏目集合不完整")
        return targets

    async def detail(self, unit, *, reservation):
        url, title = unit
        observed = datetime.now(UTC)
        return observed, await self.parsed(
            url, partial(parse_notice, title=title, url=url), reservation
        )

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(JOB))["revision"]

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        state = await self.ingest.checkpoint(JOB)
        cursor = state["cursor"]
        try:
            if cursor.get("phase") == "complete" and state["revision"] > baseline_revision:
                return cursor
            if not cursor or cursor.get("phase") == "complete":
                targets = await self.directory()
                saved = await self.query.directory()
                if set(saved) - targets.keys():
                    raise ValueError("央行目录缺少已归档公告，保留旧数据，待核实")
                today = datetime.now(CHINA).date()
                last = cursor.get("rotated_on")
                ids = sorted(targets)
                rotating = (
                    next((k for k in ids if k > cursor.get("rotated_id", "")), ids[0])
                    if ids and last != today.isoformat()
                    else None
                )
                units = [
                    targets[k]
                    for k in ids
                    if fresh or saved.get(k) != targets[k][0] or k == rotating
                ]
                cursor = dict(
                    batch_id=uuid4().hex,
                    phase="fetch",
                    page=0,
                    units=units,
                    rotated_on=today.isoformat(),
                    rotated_id=rotating or cursor.get("rotated_id", ""),
                )
            units = cursor["units"]
            self.stats.update(
                status="collecting", total_units=len(units), completed_units=cursor["page"]
            )
            async with prefetch_units(
                self,
                units,
                self.detail,
                url=START,
                domains=DOMAINS,
                first=cursor["page"],
                item_name="公告",
                retained_bytes=4096,
            ) as fetched:
                async for i, read in fetched:
                    observed, rows = await read.resolve()
                    envelopes = [
                        make_envelope(
                            source=self.source,
                            dataset=DATASET,
                            job_key=JOB,
                            business_key=f"{row['notice_id']}:{row['term_months']}",
                            batch_id=cursor["batch_id"],
                            run_id=cursor["batch_id"],
                            payload={"row": row, "page": i + 1},
                        ).model_copy(
                            update={"observed_at": observed, "source_url": row["notice_url"]}
                        )
                        for row in rows
                    ]
                    updated = dict(cursor, page=i + 1)
                    state = await publish_with_capacity(
                        self.ingest,
                        self.stats,
                        envelopes,
                        job_key=JOB,
                        expected_revision=state["revision"],
                        cursor=updated,
                    )
                    cursor = state["cursor"]
                    self.stats["completed_units"] = i + 1
            if units:
                self.stats["status"] = "awaiting_archive"
                await wait_for_archive(
                    partial(
                        self.confirmation.page_status,
                        "pbc",
                        JOB,
                        PROJECT,
                        cursor["batch_id"],
                        len(units),
                    ),
                    retry_seconds=1,
                )
            cursor = dict(cursor, phase="complete", units=[])
            await self.ingest.advance_checkpoint(
                job_key=JOB, expected_revision=state["revision"], cursor=cursor
            )
            self.stats.update(status="complete", error="")
            return cursor
        except Exception as exc:
            self.stats.update(status="error", error=self.records.sanitize_text(exc))
            if not getattr(exc, "diagnostic_recorded", False):
                await record_error_safely(
                    self.records,
                    self.stats,
                    PROJECT,
                    exc,
                    stage="collect",
                    unavailable_message="公告采集异常",
                )
            raise

    def health(self):
        return dict(self.stats)

    async def stop(self):
        self.stats["status"] = "stopped"
