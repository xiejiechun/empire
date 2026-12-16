from empire.contracts.plugin import PluginManifest
from empire.contracts.ui import NavigationContext, NavigationTarget, PageContribution
from empire.features.us_ai.contract import DAILY, TABLES
from empire.plugins.ui.plugin import UiPlugin


class UsAiUiPlugin(UiPlugin):
    manifest = PluginManifest(
        "ui.us_ai", "美股AI核心股行情浏览", provides=("ui.pages.us_ai",)
    )

    def create_pages(self):
        return (
            PageContribution(
                "us_ai",
                "美股AI核心股行情",
                "数据浏览",
                55,
                "美股12只核心股的日K、分钟分时与盘中最新报价",
                database_tables=(*TABLES, "us_ai_minute_day"),
                catalogued=True,
                category="股票数据",
                source="同花顺远航版",
                cache_policy="lru",
                management=NavigationTarget("collection", NavigationContext(task_id=DAILY)),
            ),
        )
