"""Five independent pools and one shared historical reason owner."""
from empire.contracts.bundle import FeatureBundle, OrderedContribution
from empire.contracts.dataset import DatasetContribution
from empire.contracts.task import TaskContribution, TaskDefaults
from empire.features.yuanhang_limits.collector import LimitCollector
from empire.features.yuanhang_limits.contract import POOLS
from empire.features.yuanhang_limits.dataset import LimitDataset
from empire.features.yuanhang_limits.query import LimitQuery
from empire.features.yuanhang_limits.ui import LimitsUiPlugin


def bundle(cfg):
    kinds = [*POOLS, 'reason']
    collectors = [LimitCollector(k, maintenance=k != 'reason', scope='recent') for k in kinds]
    live = [LimitCollector(k, live=True) for k in POOLS]
    mappings = [LimitDataset(k) for k in kinds]
    return FeatureBundle('yuanhang_limits', plugins=(
        OrderedContribution(41000, LimitQuery(cfg.get('redis', {}).get('namespace', 'empire'), cfg.get('archive', {}))),
        *(OrderedContribution(41010 + i, c) for i, c in enumerate(collectors)),
        *(OrderedContribution(41020 + i, c) for i, c in enumerate(live)),
        OrderedContribution(41030, LimitsUiPlugin()),
    ), tasks=tuple(OrderedContribution(41000 + i, TaskContribution(
        c.project_id, (POOLS[kinds[i]] + '（日终）' if kinds[i] != 'reason' else '历史涨跌停原因'), c.capability,
        'ths_yuanhang', ('最近10交易日优先、历史缺口另轮补齐；当天池每30分钟复核至21:00。' if c.pool in POOLS
            else '按完整日期池补齐历史、维护新增日和修订；来源空集合不证明历史边界'),
        category='涨跌停分析', source_name='同花顺远航版', parallel_downloads=True,
        default_schedule=(TaskDefaults('daily', description='每日北京时间18:00；最近10交易日优先，历史仅补缺。')
            if kinds[i] == 'reason' else TaskDefaults('interval', interval_seconds=60,
                description='15:30后核验日终并归档，每轮结束等待60秒。')),
        fresh_description=('重新核验最近10交易日；历史缺口由本项目后续有界轮次补齐。'
            if c.pool in POOLS else '重新核验有界历史批次；保留已归档事实，不清库。'), unit_name='个单元'))
        for i, c in enumerate(collectors)) + tuple(OrderedContribution(41010 + i, TaskContribution(
            c.project_id, POOLS[c.pool] + '（盘中）', c.capability, 'ths_yuanhang',
            '交易日盘中完整池变化快照，仅保存于Redis。', category='涨跌停分析',
            source_name='同花顺远航版', parallel_downloads=True, unit_name='份快照',
            default_schedule=TaskDefaults('interval', interval_seconds=60, description='盘中每轮结束等待60秒。'),
            fresh_description='盘中重新采样当天完整池。')) for i, c in enumerate(live)), datasets=tuple(OrderedContribution(41000 + i,
            DatasetContribution(m, 'incremental', {m.JOB: m.PROJECT, **({live[i].job_key: live[i].project_id} if i < len(live) else {})}))
            for i, m in enumerate(mappings)))
