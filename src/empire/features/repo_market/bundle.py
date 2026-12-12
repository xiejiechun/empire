from empire.contracts.bundle import FeatureBundle
from empire.contracts.bundle import OrderedContribution as O
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.repo_market import dataset
from empire.features.repo_market.contract import DAILY, LIVE
from empire.features.repo_market.tasks import DailyCollector, LatestQuery, LiveCollector, PriceQuery
from empire.features.repo_market.ui import RepoMarketUiPlugin


def bundle(cfg):
    daily, live = DailyCollector(), LiveCollector()
    tasks = []
    for i, (collector, title, description, schedule) in enumerate(
        (
            (
                daily,
                "国债逆回购行情（日终）",
                "沪深18个品种的已收盘日K及年化利率",
                TaskDefaults(
                    "daily", daily_time="16:35", description="北京时间16:35补历史并核对近期修订。"
                ),
            ),
            (
                live,
                "国债逆回购行情（盘中）",
                "沪深18个品种的完整最新利率快照",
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
                41050 + i,
                TaskContribution(
                    collector.project_id,
                    title,
                    collector.manifest.provides[0],
                    "ths_yuanhang",
                    description,
                    category="债券数据",
                    source_name="同花顺远航版",
                    parallel_downloads=True,
                    unit_name="个品种",
                    default_schedule=schedule,
                ),
            )
        )
    return FeatureBundle(
        "repo_market",
        tasks=tuple(tasks),
        plugins=tuple(
            O(44000 + i, p)
            for i, p in enumerate((PriceQuery(), LatestQuery(), daily, live, RepoMarketUiPlugin()))
        ),
        datasets=(
            O(
                41050,
                DatasetContribution(
                    dataset, "incremental", {daily.job_key: DAILY, live.job_key: LIVE}
                ),
            ),
        ),
    )


