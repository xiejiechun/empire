from empire.contracts.bundle import FeatureBundle
from empire.contracts.bundle import OrderedContribution as O
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.commodity import dataset
from empire.features.commodity.collector import DailyCollector, LiveCollector
from empire.features.commodity.contract import DAILY, LIVE
from empire.features.commodity.latest import LatestQuery
from empire.features.commodity.query import PriceQuery
from empire.features.commodity.ui import CommodityUiPlugin


def bundle(cfg):
    daily, live = DailyCollector(), LiveCollector()
    tasks = []
    for i, (collector, title, description, schedule) in enumerate(
        (
            (
                daily,
                "环球商品行情（日终）",
                "九个环球商品的已结束远航原生日K",
                TaskDefaults(
                    "daily", daily_time="09:00", description="北京时间09:00补历史并核对近期修订。"
                ),
            ),
            (
                live,
                "环球商品行情（盘中）",
                "五个原生市场的九项商品完整快照",
                TaskDefaults(
                    "interval",
                    interval_seconds=60,
                    description="每轮结束60秒后采样，Redis只留最新值。",
                ),
            ),
        )
    ):
        tasks.append(
            O(
                40900 + i,
                TaskContribution(
                    collector.project_id,
                    title,
                    collector.manifest.provides[0],
                    "ths_yuanhang",
                    description,
                    category="商品数据",
                    source_name="同花顺远航版",
                    parallel_downloads=True,
                    unit_name="个品种",
                    default_schedule=schedule,
                ),
            )
        )
    return FeatureBundle(
        "commodity",
        tasks=tuple(tasks),
        plugins=tuple(
            O(40900 + i, p)
            for i, p in enumerate((PriceQuery(), LatestQuery(), daily, live, CommodityUiPlugin()))
        ),
        datasets=(
            O(
                40900,
                DatasetContribution(
                    dataset, "incremental", {daily.job_key: DAILY, live.job_key: LIVE}
                ),
            ),
        ),
    )
