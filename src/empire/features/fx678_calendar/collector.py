from datetime import UTC, date, datetime, timedelta
from functools import partial
from uuid import uuid4

from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.core.time import CHINA
from empire.features.fx678_calendar.dataset import DATASET, JOB, PROJECT
from empire.features.fx678_calendar.source import BASE, START, WeekMismatch, parse_week, weekly_url
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.plugins.collectors.support import (
    publish_with_capacity,
    record_error_safely,
    wait_for_archive,
)

DOMAINS = ("rl.fx678.com",)


def plan(today, saved, rotating, fresh):
    current = today - timedelta(days=today.weekday())
    end = current + timedelta(weeks=2)
    weeks = [end - timedelta(weeks=i) for i in range((end - START).days // 7 + 1)]
    old = sorted(w for w in saved if START <= w < current - timedelta(weeks=1))
    rotate = next((w for w in old if w.isoformat() > rotating), old[0] if old else None)
    return [
        w.isoformat()
        for w in weeks
        if fresh or w not in saved or w >= current - timedelta(weeks=1) or w == rotate
    ], rotate


def encode_weeks(units):
    mask = 0
    for stamp in units:
        index = (date.fromisoformat(stamp) - START).days // 7
        mask |= 1 << index
    return format(mask, "x")


def decode_weeks(encoded):
    mask = int(encoded, 16)
    return [
        (START + timedelta(weeks=i)).isoformat()
        for i in reversed(range(mask.bit_length()))
        if mask & (1 << i)
    ]


class CalendarCollector:
    manifest = PluginManifest(
        "collector.fx678_calendar",
        "汇通财经周历",
        requires=(
            "http.fetch",
            "ingest.publish",
            "dataset.catalog",
            "archive.confirmation",
            "fx678_calendar.query",
            "collection.records",
        ),
        provides=("collector.fx678_calendar",),
    )
    project_id, job_key, source = PROJECT, JOB, "fx678"

    def __init__(self):
        self.stats = {"status": "stopped", "unit_name": "周"}
        self.request_retries = 2

    async def start(self, context):
        self.http = context.get("http.fetch")
        self.ingest = context.get("ingest.publish")
        self.confirmation = context.get("archive.confirmation")
        self.query = context.get("fx678_calendar.query")
        self.catalog = context.get("dataset.catalog")
        self.records = context.get("collection.records")
        self.stats["status"] = "idle"
        return {"collector.fx678_calendar": self}

    async def fetch(self, stamp, *, reservation):
        week = date.fromisoformat(stamp)
        for offset in (0, 2, 6):
            url = weekly_url(week + timedelta(days=offset))
            response = await self.http.request(
                "GET",
                url,
                allowed_domains=DOMAINS,
                project_id=PROJECT,
                max_retries=self.request_retries,
                reservation=reservation,
            )
            try:
                if not reservation.retain_bytes(3 * len(response.content)):
                    raise ValueError("周历正文超出计算预算")
                rows = await self.catalog.compute_lane.call(parse_week, response.content, week)
                return url, rows
            except ValueError as exc:
                if isinstance(exc, WeekMismatch) and offset != 6:
                    continue
                exc.diagnostic_recorded = await record_error_safely(
                    self.records,
                    self.stats,
                    PROJECT,
                    exc,
                    stage="source_validation",
                    unavailable_message="周历错误样本暂不可用",
                    fields=dict(
                        raw_body=response.content, request_url=url, status_code=response.status_code
                    ),
                )
                raise
            finally:
                response.close()

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(JOB))["revision"]

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        state = await self.ingest.checkpoint(JOB)
        cursor = state["cursor"]
        if cursor.get("phase") == "complete" and state["revision"] > baseline_revision:
            return cursor
        try:
            if not cursor or cursor.get("phase") == "complete":
                units, rotate = plan(
                    datetime.now(CHINA).date(),
                    await self.query.weeks(verify_rows=not cursor or fresh),
                    cursor.get("rotating", ""),
                    fresh,
                )
                cursor = dict(
                    phase="fetch",
                    page=0,
                    weeks=encode_weeks(units),
                    batch_id=uuid4().hex,
                    rotating=rotate.isoformat() if rotate else "",
                )
            units = decode_weeks(cursor["weeks"])
            self.stats.update(total_units=len(units), completed_units=cursor["page"])
            async with prefetch_units(
                self,
                units,
                self.fetch,
                url=BASE,
                domains=DOMAINS,
                first=cursor["page"],
                item_name="周",
                retained_bytes=1024 * 1024,
            ) as reads:
                async for i, read in reads:
                    url, rows = await read.resolve()
                    batch = cursor["batch_id"]
                    envelope = make_envelope(
                        source=self.source,
                        dataset=DATASET,
                        job_key=JOB,
                        business_key=units[i],
                        batch_id=batch,
                        run_id=batch,
                        payload={"page": i + 1, "rows": rows},
                    ).model_copy(update={"source_url": url, "observed_at": datetime.now(UTC)})
                    state = await publish_with_capacity(
                        self.ingest,
                        self.stats,
                        [envelope],
                        job_key=JOB,
                        expected_revision=state["revision"],
                        cursor=dict(cursor, page=i + 1),
                    )
                    cursor = state["cursor"]
                    self.stats["completed_units"] = i + 1
            if units:
                self.stats["status"] = "awaiting_archive"
                await wait_for_archive(
                    partial(
                        self.confirmation.page_status,
                        self.source,
                        JOB,
                        PROJECT,
                        cursor["batch_id"],
                        len(units),
                    ),
                    retry_seconds=1,
                )
            cursor = dict(cursor, phase="complete", weeks="0")
            await self.ingest.advance_checkpoint(
                job_key=JOB, expected_revision=state["revision"], cursor=cursor
            )
            self.stats.update(status="complete", error="")
            return cursor
        except Exception as exc:
            self.stats.update(status="error", error=self.records.sanitize_text(exc))
            if getattr(exc, "diagnostic_recorded", False):
                raise
            await record_error_safely(
                self.records,
                self.stats,
                PROJECT,
                exc,
                stage="collect",
                unavailable_message="周历采集异常",
            )
            raise

    def health(self):
        return dict(self.stats)

    async def stop(self):
        self.stats["status"] = "stopped"
