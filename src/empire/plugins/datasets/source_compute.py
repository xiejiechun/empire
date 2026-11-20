"""Retain pure source computation capacity until the ordered consumer closes it."""
import json
import pickle
from dataclasses import dataclass

from empire.contracts.data import BackpressureError

MAX_SOURCE_RESULT = 16 * 1024 * 1024


def source_execute(operation, body, subject, today):
    """Explicit pure-source allowlist; never receives a response or connection."""
    if operation == 'ths.capital':
        from empire.features.ths_capital.source import parse

        value = parse(body, subject, today)
    elif operation == 'ths.holders':
        from empire.features.holders.source import parse_all

        gaps = []
        value = (parse_all(body, subject, today, gaps=gaps), gaps)
    elif operation in ('ths.income', 'ths.balance', 'ths.cashflow'):
        from empire.features.financial_statements.contract import parse

        value = parse(operation.removeprefix('ths.'), json.loads(body), subject)
    elif operation in ('ths.industries', 'ths.industry_members'):
        from empire.features.industries.source import parse_catalog, parse_members

        html = body.decode('gb18030')
        value = parse_catalog(html) if operation == 'ths.industries' else parse_members(html, subject)
    elif operation == 'ths.index_members':
        from empire.features.yuanhang_indices.members_source import parse_members

        value = parse_members(body.decode('gb18030'), subject)
    elif operation == 'kaipanla.theme_detail':
        from empire.features.themes.detail_model import parse_detail

        value = parse_detail(json.loads(body), subject)
    else:
        raise ValueError('未知来源解析操作')
    size = len(pickle.dumps(value, protocol=5))
    if size > MAX_SOURCE_RESULT:
        raise BackpressureError('来源解析结果超过单元 IPC 上限；断点保留')
    return value, size


@dataclass
class ComputedSource:
    value: object
    lease: object = None

    def close(self):
        self.value = None
        if self.lease is not None:
            self.lease.release()
            self.lease = None


async def compute_source(catalog, operation, body, subject, today, *, reservation=None):
    if catalog is None or not catalog.compute_lane or len(body) < 8192:
        return ComputedSource(source_execute(operation, body, subject, today)[0])
    required = 2 * len(body) + 2 * MAX_SOURCE_RESULT
    budget = catalog.compute_budget
    if reservation is not None:
        if reservation.budget is not budget or not reservation.retain_bytes(required):
            raise BackpressureError('共享缓冲不足以保留来源解析输入及结果；断点保留')
        lease = None  # The ordered unit owner retains this workspace.
    else:
        lease = budget.try_reserve(required) if required <= budget.limit else None
    if lease is None and reservation is None:
        raise BackpressureError('共享缓冲不足以保留来源解析输入及结果；断点保留')
    try:
        value, size = await catalog.compute_lane.call(source_execute, operation, body, subject, today)
        if lease is not None:
            lease.shrink_to(2 * len(body) + 2 * size)
        return ComputedSource(value, lease)
    except BaseException:
        # ComputeLane settles actual work before cancellation can reach here.
        if lease is not None:
            lease.release()
        raise
