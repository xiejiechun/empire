"""Internal, allowlisted dataset contributions consumed by the archive catalog."""

from dataclasses import dataclass, field
from types import ModuleType

from empire.core.identity import safe_project_id


@dataclass(frozen=True)
class DatasetContribution:
    mapping: ModuleType | object
    mode: str
    projects: dict[str, str] = field(default_factory=dict)
    stale_outcome: str = "complete"
    schema_version: int = 1
    confirmation: str = ""
    batch_independent: bool = False
    process_safe: bool = False
    archive_tables: tuple[str, ...] = ()
    batch_conflict_field: str = ""
    batch_state_units: bool = False

    def __post_init__(self):
        if (not isinstance(self.archive_tables, tuple) or len(self.archive_tables) > 64
                or any(not isinstance(name, str) or not name for name in self.archive_tables)
                or len(set(self.archive_tables)) != len(self.archive_tables)):
            raise ValueError('并行归档须显式声明经审阅的完整业务表集合')
        if type(self.process_safe) is not bool or self.process_safe and not self.batch_independent:
            raise ValueError('纯计算进程仅可用于显式独立增量单元')
        if type(self.batch_independent) is not bool or self.batch_independent and self.mode != 'incremental':
            raise ValueError('仅独立增量单元可声明事务批处理')
        if (not isinstance(self.batch_conflict_field, str)
                or self.batch_conflict_field and not self.batch_independent):
            raise ValueError('归档合批冲突字段仅适用于独立增量单元')
        if type(self.batch_state_units) is not bool or self.batch_state_units and (
                not self.batch_independent or not callable(getattr(self.mapping, 'state_unit', None))):
            raise ValueError('状态合写须声明独立事务单元及局部状态路径')
        if type(self.schema_version) is not int or self.schema_version < 1:
            raise ValueError('数据贡献 schema_version 须为正整数')
        if self.confirmation and (not isinstance(self.confirmation, str) or safe_project_id(self.confirmation) != self.confirmation):
            raise ValueError("数据贡献的归档确认身份无效")
        datasets = getattr(self.mapping, "DATASETS", None)
        namespace = getattr(self.mapping, "FINGERPRINT_NAMESPACE", None)
        if (not isinstance(datasets, set) or not datasets
                or not all(isinstance(value, str) and value for value in datasets)):
            raise ValueError("数据贡献必须声明非空 DATASETS")
        if self.mode not in ("aggregate", "incremental"):
            raise ValueError("数据贡献归档模式必须是 aggregate 或 incremental")
        if not isinstance(namespace, str) or not namespace:
            raise ValueError("数据贡献必须声明 fingerprint namespace")
        if self.mode == "aggregate" and not callable(getattr(self.mapping, "assemble", None)):
            raise ValueError("聚合数据贡献必须提供 assemble")
        if (self.mode == "aggregate"
                and not callable(getattr(self.mapping, "aggregate_result_keys", None))):
            raise ValueError("聚合数据贡献必须声明运行结果键")
        if self.stale_outcome not in ("complete", "superseded"):
            raise ValueError("过时数据结果状态无效")
        for job_key, project_id in self.projects.items():
            if safe_project_id(job_key) != job_key or safe_project_id(project_id) != project_id:
                raise ValueError("数据贡献的任务和项目 ID 无效")

    @property
    def datasets(self):
        return self.mapping.DATASETS

    @property
    def namespace(self):
        return self.mapping.FINGERPRINT_NAMESPACE

    @property
    def version(self):
        return self.mapping.FINGERPRINT_VERSION

    def project_id(self, envelope):
        return self.projects.get(envelope.job_key, safe_project_id(envelope.job_key or envelope.source))

    def is_complete(self, envelope):
        predicate = getattr(self.mapping, "is_complete", None)
        return predicate(envelope) if predicate else envelope.dataset.endswith(".complete")
