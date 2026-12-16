from empire.contracts.bundle import FeatureBundle
from empire.contracts.bundle import OrderedContribution as O
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.yuanhang_level1 import dataset
from empire.features.yuanhang_level1.query import Latest, Query
from empire.features.yuanhang_level1.tasks import Daily, Live


def bundle(cfg):
    daily, live = Daily(), Live()
    tasks = []
    for i, (plugin, title, schedule) in enumerate((
        (daily, 'A股五档 Tick（日终）', TaskDefaults('daily', daily_time='15:35',
            description='15:35 核对最近两日并从日线补可用历史五档和竞价。')),
        (live, 'A股五档 Tick（盘中）', TaskDefaults('interval', interval_seconds=3,
            description='交易时段含开收竞价，每轮结束三秒后更新最新盘口。')),
    )):
        tasks.append(O(46000+i, TaskContribution(plugin.project_id, title, plugin.manifest.provides[0],
                       dataset.SOURCE, schedule.description, category='股票数据', source_name='同花顺远航版',
                       default_enabled=False, parallel_downloads=True, default_schedule=schedule,
                       unit_name='个交易日' if i == 0 else '只证券')))
    mapping = DatasetContribution(dataset, 'incremental', {p.job_key: p.project_id for p in (daily, live)},
                                  batch_independent=True, process_safe=True, archive_tables=(dataset.TABLE,),
                                  batch_conflict_field='key')
    return FeatureBundle('yuanhang_level1', tasks=tuple(tasks), datasets=(O(46000, mapping),),
                         plugins=tuple(O(46000+i, p) for i, p in enumerate((Query(), Latest(), daily, live))))
