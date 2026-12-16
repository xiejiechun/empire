"""Fixed-scope commodity tasks using the normal publisher and archive confirmation."""

from datetime import UTC, datetime
from functools import partial
from uuid import uuid4

from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.features.commodity import contract, native
from empire.features.commodity.contract import (
    SOURCE,
    cutoff,
)
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.plugins.collectors.support import publish_with_capacity, wait_for_archive

BASE = "https://10jqka.com.cn/"
COMMON = ("http.fetch", "ingest.publish", "yuanhang.identity", "collection.records")


class Collector:
    market = contract

    def __init__(self, project):
        self.project_id, self.job_key = project, project + "-v1"
        self.request_retries = 2
        self.selected_codes = None
        self.stats = {"status": "stopped"}

    async def start(self, context):
        self.http, self.ingest, self.identity, self.records = (context.get(k) for k in COMMON)
        self.query = context.get(self.query_capability)
        self.stats["status"] = "idle"
        return {self.manifest.provides[0]: self}

    async def stop(self):
        self.stats["status"] = "stopped"

    def health(self):
        return dict(self.stats)


class LiveCollector(Collector):
    query_capability = "commodity.latest.query"
    manifest = PluginManifest(
        "collector.commodity_live",
        "环球商品盘中",
        requires=(*COMMON, query_capability),
        provides=("collector.commodity_live",),
    )

    def __init__(self):
        super().__init__(self.market.LIVE)

    async def publish_live(self, rows, observed):
        await self.ingest.publish_volatile(self.project_id, partial(self.query.save, rows, observed))

    async def checkpoint_revision(self):
        return 0

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        observed = datetime.now(UTC).isoformat(timespec="microseconds")
        groups = {}
        for code, p in self.market.PRODUCTS.items():
            groups.setdefault(p[0], []).append(code)
        rows = {}
        self.stats.update(
            status="collecting",
            collected=0,
            total_units=len(self.market.PRODUCTS),
            completed_units=0,
        )

        async def download(codes, *, reservation):
            return await native.fetch(self, codes, reservation=reservation)

        try:
            async with prefetch_units(
                self,
                list(groups.values()),
                download,
                url=BASE,
                domains=("10jqka.com.cn",),
                item_name="商品市场",
            ) as reads:
                async for _, read in reads:
                    rows.update(await read.resolve())
                    self.stats["completed_units"] = len(rows)
            await self.publish_live(rows, observed)
            self.stats.update(status="complete", collected=len(rows))
            return dict(
                phase="complete", collected=len(rows), storage="redis_only", queued_messages=0
            )
        except BaseException:
            self.stats["status"] = "paused"
            raise


class DailyCollector(Collector):
    query_capability = "commodity.daily.query"
    manifest = PluginManifest(
        "collector.commodity_daily",
        "环球商品日终",
        requires=(*COMMON, query_capability, "archive.confirmation", "dataset.catalog"),
        provides=("collector.commodity_daily",),
    )

    def __init__(self):
        super().__init__(self.market.DAILY)

    async def start(self, context):
        result = await super().start(context)
        self.confirmation = context.get("archive.confirmation")
        self.catalog = context.get("dataset.catalog")
        return result

    async def history(self, code, start, end, reservation):
        return await native.fetch(self, [code], first=start, last=end, reservation=reservation)

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(self.job_key))["revision"]

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        state = await self.ingest.checkpoint(self.job_key)
        cur = state["cursor"]
        if cur.get("phase") == "complete" and state["revision"] > baseline_revision and not fresh:
            return cur
        if cur.get("phase") not in ("collecting", "awaiting_archive"):
            codes = list(
                self.market.PRODUCTS if self.selected_codes is None else self.selected_codes
            )
            if (
                not codes
                or not set(codes) <= self.market.PRODUCTS.keys()
                or len(codes) != len(set(codes))
            ):
                raise ValueError("商品日K范围无效")
            through = getattr(self.market, 'cutoff', cutoff)(datetime.now(UTC))
            plans = await self.query.plans(codes, through, fresh)
            cur = dict(
                phase="collecting",
                codes=codes,
                plans=plans,
                through=through,
                next_index=0,
                next_year=0,
                pages=0,
                collected=0,
                batch_id=uuid4().hex,
            )
        self.stats.update(
            status="collecting",
            total_units=len(cur["codes"]),
            completed_units=cur["next_index"],
            collected=cur["collected"],
        )

        async def download(code, *, reservation):
            first, _ = cur["plans"][code]
            start = (
                max(first, f"{resumed_year:04d}-01-01")
                if code == resume_code and resumed_year
                else first
            )
            observed = datetime.now(UTC)
            return await self.history(code, start, cur["through"], reservation), observed

        try:
            if cur["phase"] == "collecting":
                remain = cur["codes"][cur["next_index"] :]
                resume_code = remain[0] if remain else None
                resumed_year = cur["next_year"]
                async with prefetch_units(
                    self,
                    remain,
                    download,
                    url=BASE,
                    domains=("10jqka.com.cn",),
                    item_name="商品品种",
                    retained_bytes=2 * 1024 * 1024,
                ) as reads:
                    async for i, read in reads:
                        code = remain[i]
                        rows, observed = await read.resolve()
                        first, origin = cur["plans"][code]
                        origin = origin or rows[0][0]
                        first = max(origin, first)
                        by_year = {}
                        for row in rows:
                            by_year.setdefault(int(row[0][:4]), []).append(row)
                        end_year = int(cur["through"][:4])
                        for year in range(max(int(first[:4]), cur["next_year"]), end_year + 1):
                            window = by_year.get(year, [])
                            page = cur["pages"] + 1
                            payload = dict(
                                code=code,
                                page=page,
                                rows=window,
                                origin=origin,
                                start=max(first, f"{year}-01-01"),
                                through=min(cur["through"], f"{year}-12-31"),
                            )
                            env = make_envelope(
                                source=SOURCE,
                                dataset=self.market.DATASET,
                                business_key=f"{self.market.identity(code)}:{year}",
                                job_key=self.job_key,
                                batch_id=cur["batch_id"],
                                run_id=cur["batch_id"],
                                payload=payload,
                            ).model_copy(
                                update=dict(
                                    observed_at=observed,
                                    source_url=f"yuanhang://210/{self.market.PRODUCTS[code][0]}/{code}",
                                )
                            )
                            cur = dict(
                                cur,
                                pages=page,
                                collected=cur["collected"] + len(window),
                                next_year=year + 1,
                            )
                            if year == end_year:
                                cur.update(next_year=0, next_index=cur["next_index"] + 1)
                            else:
                                cur["plans"] = {**cur["plans"], code: [first, origin]}
                            state = await publish_with_capacity(
                                self.ingest,
                                self.stats,
                                [env],
                                job_key=self.job_key,
                                expected_revision=state["revision"],
                                cursor=cur,
                            )
                            self.stats.update(
                                collected=cur["collected"], completed_units=cur["next_index"]
                            )
                cur = dict(cur, phase="awaiting_archive")
                state = await self.ingest.advance_checkpoint(
                    job_key=self.job_key, expected_revision=state["revision"], cursor=cur
                )
            self.stats["status"] = "awaiting_archive"
            await wait_for_archive(
                partial(
                    self.confirmation.page_status,
                    SOURCE,
                    self.job_key,
                    self.project_id,
                    cur["batch_id"],
                    cur["pages"],
                ),
                retry_seconds=1,
            )
            cur = dict(cur, phase="complete")
            await self.ingest.advance_checkpoint(
                job_key=self.job_key, expected_revision=state["revision"], cursor=cur
            )
            self.stats["status"] = "complete"
            return {k: v for k, v in cur.items() if k not in ("plans", "codes")}
        except BaseException:
            self.stats["status"] = "paused"
            raise
