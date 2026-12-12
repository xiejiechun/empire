from empire.contracts.bundle import FeatureBundle
from empire.contracts.bundle import OrderedContribution as O
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.world_index import dataset
from empire.features.world_index.contract import DAILY, LIVE
from empire.features.world_index.tasks import DailyCollector, LatestQuery, LiveCollector, PriceQuery
from empire.features.world_index.ui import WorldIndexUiPlugin


def bundle(cfg):
    daily, live = DailyCollector(), LiveCollector()
    tasks = []
    for i, (collector, title, description, schedule) in enumerate(
        (
            (
                daily,
                "环球指数行情（日终）",
                "四个地区28项指数及连续合约的已结束远航原生日K",
                TaskDefaults(
                    "daily", daily_time="09:00", description="北京时间09:00补历史并核对近期修订。"
                ),
            ),
            (
                live,
                "环球指数行情（盘中）",
                "三个原生市场的24项指数完整快照",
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
                40950 + i,
                TaskContribution(
                    collector.project_id,
                    title,
                    collector.manifest.provides[0],
                    "ths_yuanhang",
                    description,
                    category="指数数据",
                    source_name="同花顺远航版",
                    parallel_downloads=True,
                    unit_name="个品种",
                    default_schedule=schedule,
                ),
            )
        )
    return FeatureBundle(
        "world_index",
        tasks=tuple(tasks),
        plugins=tuple(
            O(40950 + i, p)
            for i, p in enumerate((PriceQuery(), LatestQuery(), daily, live, WorldIndexUiPlugin()))
        ),
        datasets=(
            O(
                40950,
                DatasetContribution(
                    dataset, "incremental", {daily.job_key: DAILY, live.job_key: LIVE}
                ),
            ),
        ),
    )


