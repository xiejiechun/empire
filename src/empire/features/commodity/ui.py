from empire.contracts.plugin import PluginManifest
from empire.contracts.ui import NavigationContext, NavigationTarget, PageContribution
from empire.features.commodity.contract import DAILY, TABLES
from empire.plugins.ui.plugin import UiPlugin


class CommodityUiPlugin(UiPlugin):
    manifest = PluginManifest("ui.commodity", "环球商品行情浏览", provides=("ui.pages.commodity",))

    def create_pages(self):
        return (
            PageContribution(
                "commodity",
                "环球商品行情",
                "数据浏览",
                54,
                "九品种远航日K与盘中快照",
                database_tables=tuple(TABLES),
                catalogued=True,
                category="商品数据",
                source="同花顺远航版",
                cache_policy="lru",
                management=NavigationTarget("collection", NavigationContext(task_id=DAILY)),
            ),
        )
