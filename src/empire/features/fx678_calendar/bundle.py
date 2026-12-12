from empire.contracts.bundle import FeatureBundle, OrderedContribution
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.fx678_calendar import dataset
from empire.features.fx678_calendar.collector import CalendarCollector
from empire.features.fx678_calendar.query import CalendarQuery


def bundle(cfg):
    collector = CalendarCollector()
    return FeatureBundle(
        "fx678_calendar",
        plugins=(
            OrderedContribution(45200, CalendarQuery()),
            OrderedContribution(45201, collector),
        ),
        tasks=(
            OrderedContribution(
                45200,
                TaskContribution(
                    dataset.PROJECT,
                    "全球财经周历",
                    collector.manifest.provides[0],
                    "fx678",
                    "各地区财经数据、大事和假期",
                    category="宏观数据",
                    source_name="汇通财经",
                    unit_name="周",
                    parallel_downloads=True,
                    default_schedule=TaskDefaults(
                        "interval",
                        interval_seconds=3600,
                        description="每小时更新近期数据和未来两周排期。",
                    ),
                ),
            ),
        ),
        datasets=(
            OrderedContribution(
                45200, DatasetContribution(dataset, "incremental", {dataset.JOB: dataset.PROJECT})
            ),
        ),
    )
