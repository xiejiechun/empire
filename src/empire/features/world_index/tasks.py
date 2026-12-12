"""Task and query declarations for the three global index regions."""

from datetime import date, timedelta
from decimal import Decimal

from empire.contracts.plugin import PluginManifest
from empire.features.commodity import collector, latest, query
from empire.features.world_index import contract


class PriceQuery(query.PriceQuery):
    market = contract
    coverage_overlap = True

    async def plans(self, codes, through, fresh):
        plans = await super().plans(codes, through, fresh)
        # A long response can start later than the verified DJI source origin.
        if "DJI" in plans:
            _, origin = plans["DJI"]
            if origin and origin > contract.START:
                plans["DJI"] = (contract.START, None)
        return plans

    manifest = PluginManifest(
        "data.world_index_daily",
        "环球指数日线查询",
        requires=("mysql.store",),
        provides=("world_index.daily.query",),
    )


class LatestQuery(latest.LatestQuery):
    market = contract.LIVE_MARKET
    manifest = PluginManifest(
        "data.world_index_latest",
        "环球指数盘中查询",
        requires=("redis.store",),
        provides=("world_index.latest.query",),
    )

    async def save(self, rows, observed):
        for code, row in rows.items():
            row["region"] = contract.region(code)
            previous = row["reference_price"]
            latest_price = row["latest"]
            delta = (
                Decimal(latest_price) - Decimal(previous)
                if latest_price is not None and previous is not None else None
            )
            row["change"] = format(delta, "f") if delta is not None else None
            row["change_percent"] = (
                format(100 * delta / Decimal(previous), ".2f")
                if delta is not None and Decimal(previous)
                else None
            )
        return await super().save(rows, observed)


class DailyCollector(collector.DailyCollector):
    market = contract
    query_capability = "world_index.daily.query"
    manifest = PluginManifest(
        "collector.world_index_daily",
        "环球指数日终",
        requires=(*collector.COMMON, query_capability, "archive.confirmation", "dataset.catalog"),
        provides=("collector.world_index_daily",),
    )

    async def history(self, code, start, end, reservation):
        rows = await super().history(code, start, end, reservation)
        if code == "DJI" and start == contract.START and rows[0][0] > start:
            before = date.fromisoformat(rows[0][0]) - timedelta(days=1)
            prefix = await super().history(code, start, before.isoformat(), reservation)
            if prefix[0][0] != start or len(prefix) + len(rows) > contract.MAX_DATES:
                raise ValueError("道指历史未覆盖已核验的来源起点")
            rows = prefix + rows
        return rows


class LiveCollector(collector.LiveCollector):
    market = contract.LIVE_MARKET
    query_capability = "world_index.latest.query"
    manifest = PluginManifest(
        "collector.world_index_live",
        "环球指数盘中",
        requires=(*collector.COMMON, query_capability),
        provides=("collector.world_index_live",),
    )
