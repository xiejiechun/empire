from empire.contracts.bundle import FeatureBundle
from empire.contracts.bundle import OrderedContribution as O
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.us_ai import dataset
from empire.features.us_ai.contract import DAILY, LIVE
from empire.features.us_ai.tasks import DailyCollector, LatestQuery, LiveCollector, PriceQuery
from empire.features.us_ai.ui import UsAiUiPlugin


def bundle(cfg):
    daily, live = DailyCollector(), LiveCollector()
    tasks = []
    for i, (collector, title, description, schedule) in enumerate(
        (
            (
                daily,
                "美股AI核心股行情（日终）",
                "美股12只核心股的已收盘日K",
                TaskDefaults(
                    "daily", daily_time="07:00", description="北京时间07:00补历史并核对近期修订。"
                ),
            ),
            (
                live,
                "美股AI核心股行情（盘中）",
                "美股12只核心股的完整行情快照",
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
                45300 + i,
                TaskContribution(
                    collector.project_id,
                    title,
                    collector.manifest.provides[0],
                    "ths_yuanhang",
                    description,
                    category="股票数据",
                    source_name="同花顺远航版",
                    parallel_downloads=True,
                    unit_name="只股票",
                    default_schedule=schedule,
                ),
            )
        )
    return FeatureBundle(
        "us_ai",
        tasks=tuple(tasks),
        plugins=tuple(
            O(45300 + i, p)
            for i, p in enumerate((PriceQuery(), LatestQuery(), daily, live, UsAiUiPlugin()))
        ),
        datasets=(
            O(
                45300,
                DatasetContribution(
                    dataset, "incremental", {daily.job_key: DAILY, live.job_key: LIVE}
                ),
            ),
        ),
    )


