"""Shared 207 download with independent intraday and archive lifecycles."""
from datetime import UTC, datetime, time
from functools import partial
from uuid import uuid4

from empire.contracts.collector import CollectionSourceGap
from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.features.commodity import collector
from empire.features.us_ai import contract, minutes
from empire.features.us_ai.minute_dataset import DATASET, PROJECT, SOURCE
from empire.features.yuanhang.authenticated import authenticated
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.plugins.collectors.support import publish_with_capacity, wait_for_archive
from empire.sources.yuanhang_transport import request
from empire.sources.yuanhang_wire import EmptyHistoryResponse

OPTIONS = dict(url=collector.BASE, domains=("10jqka.com.cn",), retained_bytes=minutes.MAX_BYTES,
               item_name="美股证券日")


async def fetch(task, unit, *, reservation, last=None):
    day, code = unit
    market, service, _ = contract.PRODUCTS[code]
    query = (f"id=207&market={market}&code={minutes.native_symbol(code, day)}&date={day:%Y%m%d}"
             "&datatype=1,10,13,19&zipversion=2&instance=1").encode("ascii")

    async def decode(body, limit, reserve):
        if not len(body) <= minutes.MAX_BYTES <= limit:
            raise ValueError("美股分时响应超出预算")
        reserve(minutes.MAX_BYTES)
        return await task.catalog.compute_lane.call(minutes.parse, body, code, day, last)

    async def exchange(session, *, reservation):
        return await request(task.http, session, query, decode, project_id=task.project_id,
                             service=service, reservation=reservation)

    started = datetime.now(UTC)
    return started, await authenticated(task, exchange, reservation=reservation)


class LiveCollector(collector.LiveCollector):
    market = contract
    query_capability = "us_ai.latest.query"
    manifest = PluginManifest("collector.us_ai_live", "美股AI核心股盘中",
                              requires=(*collector.COMMON, query_capability, "dataset.catalog"),
                              provides=("collector.us_ai_live",))

    async def start(self, context):
        self.catalog = context.get("dataset.catalog")
        return await super().start(context)

    async def publish_live(self, rows, observed):
        await super().publish_live(rows, observed)
        now = minutes.local_time(datetime.fromisoformat(observed))
        self.stats.update(minute_points=0, current_unit="")
        if now.weekday() >= 5 or not time(9, 30) <= now.time() < time(16, 30):
            return
        units = [(now.date(), symbol) for symbol in contract.PRODUCTS]
        download = partial(fetch, self, last=now.hour * 60 + now.minute)
        data = {}
        async with prefetch_units(self, units, download, **OPTIONS) as reads:
            async for index, read in reads:
                try:
                    _, points = await read.resolve()
                except EmptyHistoryResponse:
                    continue
                data[units[index][1]] = points
        if not data:
            self.stats["current_unit"] = "当日分时暂无数据"
            return
        if len(data) != len(units):
            raise CollectionSourceGap("美股分时缺少 " + "、".join(sorted(contract.PRODUCTS.keys() - data.keys())))
        await self.ingest.publish_volatile(self.project_id, partial(
            self.query.save_minutes, now.date(), data, observed))
        self.stats["minute_points"] = sum(map(len, data.values()))


class MinuteCollector(collector.Collector):
    query_capability = "us_ai.minutes.query"
    manifest = PluginManifest("collector.us_ai_minutes", "美股AI核心股分时日终",
                              requires=(*collector.COMMON, query_capability, "dataset.catalog", "archive.confirmation"),
                              provides=("collector.us_ai_minutes",))

    def __init__(self):
        super().__init__(PROJECT)

    async def start(self, context):
        self.catalog = context.get("dataset.catalog")
        self.confirmation = context.get("archive.confirmation")
        return await super().start(context)

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(self.job_key))["revision"]

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        state = await self.ingest.checkpoint(self.job_key)
        cur = state["cursor"]
        if cur.get("phase") == "complete" and state["revision"] > baseline_revision and not fresh:
            return cur
        if cur.get("phase") not in ("collecting", "awaiting_archive"):
            codes = list(contract.PRODUCTS if self.selected_codes is None else self.selected_codes)
            if not codes or len(set(codes)) != len(codes) or not set(codes) <= contract.PRODUCTS.keys():
                raise ValueError("美股分时范围无效")
            cur = dict(phase="collecting", through=contract.cutoff(datetime.now(UTC)),
                       codes=codes, refresh=fresh, pages=0, collected=0, batch_id=uuid4().hex, gaps=0)
        self.stats.update(status=cur["phase"], collected=cur["collected"], source_gap_units=cur["gaps"],
                          current_unit="", queued_messages=cur["pages"], queued_records=0)
        try:
            if cur["phase"] == "collecting":
                state = await self.collect(state, cur)
                cur = state["cursor"]
            self.stats.update(status="awaiting_archive", current_unit="等待分时归档")
            if cur["pages"]:
                await wait_for_archive(partial(self.confirmation.page_status, SOURCE, self.job_key,
                    self.project_id, cur["batch_id"], cur["pages"]), retry_seconds=1)
            phase = "source_gap" if cur["gaps"] else "complete"
            result = dict(cur, phase=phase)
            await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state["revision"],
                                                 cursor=result)
            if cur["gaps"]:
                raise CollectionSourceGap(f"分时缺口 {cur['gaps']} 个，首个 {cur['first_gap']}，下轮补查")
            self.stats["status"] = "complete"
            return result
        except BaseException:
            self.stats["status"] = "paused"
            raise

    async def collect(self, state, cur):
        units = await self.query.plan(cur["through"], cur["codes"], cur["refresh"])
        if cur.get("scan"):
            units = [(d, c) for d, c in units if [d.isoformat(), c] < cur["scan"]]
        start = cur["pages"]
        self.stats.update(total_units=start + cur["gaps"] + len(units), completed_units=start)
        empty_streak = 0
        async with prefetch_units(self, units, partial(fetch, self), **OPTIONS) as reads:
            async for i, read in reads:
                day, code = units[i]
                key = f"{contract.identity(code)}:{day}"
                self.stats["current_unit"] = key
                try:
                    observed, rows = await read.resolve()
                    empty_streak = 0
                except (EmptyHistoryResponse, minutes.IncompleteDay) as exc:
                    reason = "分时为空" if isinstance(exc, EmptyHistoryResponse) else str(exc)
                    await self.records.add_error(self.project_id, stage="minute_gap",
                        error=f"{key} {reason}", record_id=f"{cur['batch_id']}:{key}",
                        metadata=dict(unified_code=contract.identity(code), trade_date=str(day)))
                    cur = dict(cur, gaps=cur["gaps"] + 1, first_gap=cur.get("first_gap", key))
                    self.stats["source_gap_units"] = cur["gaps"]
                    empty_streak += 1
                    if empty_streak >= len(contract.PRODUCTS):
                        raise CollectionSourceGap(f"{key} 连续十二个证券日分时缺失或无效，保留扫描位置")
                    continue
                except ValueError as exc:
                    raise ValueError(f"{key} {exc}") from exc
                page = cur["pages"] + 1
                env = make_envelope(source=SOURCE, dataset=DATASET, business_key=key, job_key=self.job_key,
                    batch_id=cur["batch_id"], run_id=cur["batch_id"],
                    payload=dict(code=code, day=str(day), rows=rows, page=page)).model_copy(
                        update=dict(observed_at=observed, source_url=f"yuanhang://207/{contract.PRODUCTS[code][0]}/{minutes.native_symbol(code, day)}/{day}"))
                cur = dict(cur, pages=page, collected=cur["collected"] + len(rows), scan=[str(day), code])
                state = await publish_with_capacity(self.ingest, self.stats, [env], job_key=self.job_key,
                                                    expected_revision=state["revision"], cursor=cur)
                self.stats.update(completed_units=page, collected=cur["collected"], queued_messages=page,
                                  queued_records=page - start)
        return await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state["revision"],
                                                    cursor=dict(cur, phase="awaiting_archive"))
