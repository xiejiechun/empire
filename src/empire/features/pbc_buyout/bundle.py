from empire.contracts.bundle import FeatureBundle, OrderedContribution
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.pbc_buyout import dataset
from empire.features.pbc_buyout.collector import BuyoutCollector
from empire.features.pbc_buyout.query import BuyoutQuery


def bundle(cfg):
    collector = BuyoutCollector()
    return FeatureBundle(
        "pbc_buyout",
        plugins=(OrderedContribution(45100, BuyoutQuery()), OrderedContribution(45101, collector)),
        tasks=(
            OrderedContribution(
                45100,
                TaskContribution(
                    dataset.PROJECT,
                    "央行买断式逆回购招标公告",
                    collector.manifest.provides[0],
                    "pbc",
                    "逐笔保存央行招标计划、操作日及到期依据",
                    category="宏观数据",
                    source_name="中国人民银行",
                    unit_name="份公告",
                    parallel_downloads=True,
                    default_schedule=TaskDefaults(
                        "daily", daily_time="18:00", description="北京时间18:00检查招标公告。"
                    ),
                ),
            ),
        ),
        datasets=(
            OrderedContribution(
                45100, DatasetContribution(dataset, "incremental", {dataset.JOB: dataset.PROJECT})
            ),
        ),
    )
