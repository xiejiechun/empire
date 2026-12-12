"""US AI equity quote tasks and queries."""


from empire.contracts.plugin import PluginManifest
from empire.features.commodity import collector, latest, query
from empire.features.us_ai import contract


class PriceQuery(query.PriceQuery):
    market = contract
    coverage_overlap = True

    manifest = PluginManifest(
        "data.us_ai_daily",
        "美股AI核心股日线查询",
        requires=("mysql.store",),
        provides=("us_ai.daily.query",),
    )


    async def browse(self, *args, **kwargs):
        page = await super().browse(*args, **kwargs)
        warnings = []
        for row in page["rows"]:
            low, high = row["low"], row["high"]
            if high < low:
                reasons = ["最高价低于最低价"]
            else:
                reasons = [label for field, label in (("open", "开盘价超界"), ("close", "收盘价超界"))
                           if not low <= row[field] <= high]
            if reasons:
                warnings.append(f"{row['unified_code']} {row['trade_date']}（{'、'.join(reasons)}）")
        if warnings:
            page["message"] = "日线价格关系异常，已保留来源原值：" + "；".join(warnings)
        return page


class LatestQuery(latest.LatestQuery):
    market = contract
    manifest = PluginManifest(
        "data.us_ai_latest",
        "美股AI核心股盘中查询",
        requires=("redis.store",),
        provides=("us_ai.latest.query",),
    )


class DailyCollector(collector.DailyCollector):
    market = contract
    query_capability = "us_ai.daily.query"
    manifest = PluginManifest(
        "collector.us_ai_daily",
        "美股AI核心股日终",
        requires=(*collector.COMMON, query_capability, "archive.confirmation", "dataset.catalog"),
        provides=("collector.us_ai_daily",),
    )


class LiveCollector(collector.LiveCollector):
    market = contract
    query_capability = "us_ai.latest.query"
    manifest = PluginManifest(
        "collector.us_ai_live",
        "美股AI核心股盘中",
        requires=(*collector.COMMON, query_capability),
        provides=("collector.us_ai_live",),
    )
