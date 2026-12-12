from empire.contracts.plugin import PluginManifest
from empire.contracts.ui import NavigationContext, NavigationTarget, PageContribution
from empire.features.world_index.contract import DAILY, TABLES
from empire.plugins.ui.plugin import UiPlugin


class WorldIndexUiPlugin(UiPlugin):
    manifest = PluginManifest(
        "ui.world_index", "环球指数行情浏览", provides=("ui.pages.world_index",)
    )

    def create_pages(self):
        return (
            PageContribution(
                "world_index",
                "环球指数行情",
                "数据浏览",
                55,
                "28项远航日K与24项盘中快照",
                database_tables=tuple(TABLES),
                catalogued=True,
                category="指数数据",
                source="同花顺远航版",
                cache_policy="lru",
                management=NavigationTarget("collection", NavigationContext(task_id=DAILY)),
            ),
        )
