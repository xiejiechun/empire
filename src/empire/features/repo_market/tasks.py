"""Shanghai and Shenzhen exchange repo quote tasks and queries."""


from empire.contracts.plugin import PluginManifest
from empire.features.commodity import collector, latest, query
from empire.features.repo_market import contract


class PriceQuery(query.PriceQuery):
    market = contract
    coverage_overlap = True

    manifest = PluginManifest(
        "data.repo_market_daily",
        "国债逆回购日线查询",
        requires=("mysql.store",),
        provides=("repo_market.daily.query",),
    )


class LatestQuery(latest.LatestQuery):
    market = contract
    manifest = PluginManifest(
        "data.repo_market_latest",
        "国债逆回购盘中查询",
        requires=("redis.store",),
        provides=("repo_market.latest.query",),
    )


class DailyCollector(collector.DailyCollector):
    market = contract
    query_capability = "repo_market.daily.query"
    manifest = PluginManifest(
        "collector.repo_market_daily",
        "国债逆回购日终",
        requires=(*collector.COMMON, query_capability, "archive.confirmation", "dataset.catalog"),
        provides=("collector.repo_market_daily",),
    )


class LiveCollector(collector.LiveCollector):
    market = contract
    query_capability = "repo_market.latest.query"
    manifest = PluginManifest(
        "collector.repo_market_live",
        "国债逆回购盘中",
        requires=(*collector.COMMON, query_capability),
        provides=("collector.repo_market_live",),
    )
