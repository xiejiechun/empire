from empire.contracts.plugin import PluginManifest
from empire.contracts.ui import NavigationContext, NavigationTarget, PageContribution
from empire.features.repo_market.contract import DAILY, TABLES
from empire.plugins.ui.plugin import UiPlugin


class RepoMarketUiPlugin(UiPlugin):
    manifest = PluginManifest(
        "ui.repo_market", "国债逆回购行情浏览", provides=("ui.pages.repo_market",)
    )

    def create_pages(self):
        return (
            PageContribution(
                "repo_market",
                "国债逆回购行情",
                "数据浏览",
                55,
                "沪深18个品种的日K与盘中最新报价",
                database_tables=tuple(TABLES),
                catalogued=True,
                category="债券数据",
                source="同花顺远航版",
                cache_policy="lru",
                management=NavigationTarget("collection", NavigationContext(task_id=DAILY)),
            ),
        )
