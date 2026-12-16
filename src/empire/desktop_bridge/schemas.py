"""Renderer input is untrusted; no arbitrary capability, method or plugin access."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from empire.contracts.stock_factors import FACTORS
from empire.contracts.task import normalize_daily_time

Identifier = Annotated[str, Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_.:-]+$')]


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Request(Model):
    id: Identifier
    operation: str = Field(min_length=1, max_length=64)
    session_id: str = Field(default='', max_length=64)
    operation_id: Identifier | None = None
    params: dict = Field(default_factory=dict)


class Empty(Model):
    pass


class OverseasPair(Model):
    symbol: str = Field(pattern=r'^[A-Z]{1,5}$')
    code: str = Field(pattern=r'^[0-9]{6}\.(SH|SZ)$')
    end: str = Field(default='', pattern=r'^(?:[0-9]{4}-[0-9]{2}-[0-9]{2})?$')


class ThemeObservation(Model):
    theme_id: str = Field(pattern=r'^(el-nino|ai-overseas|ai-mapping|us-ai-core|[0-9]{1,32})$')
    page: int = Field(default=1, ge=1, le=50000)


class EpisodeReturns(Model):
    anchor: Literal['onset', 'fifth', 'matched']
    months: Literal[1, 3, 6, 12]


class StockCycles(Model):
    code: str = Field(pattern=r'^[0-9]{6}\.(SH|SZ|BJ)$')


class ReviewMarket(Model):
    date: str = Field(pattern=r'^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$')

    @field_validator('date')
    @classmethod
    def valid_date(cls, value):
        from datetime import date
        date.fromisoformat(value)
        return value


_factor_keys = '|'.join(f['key'] for f in FACTORS)
FactorKey = Annotated[str, Field(pattern=rf'^({_factor_keys}|u_[0-9a-f]{{12}})$')]
FiniteNumber = Annotated[float, Field(allow_inf_nan=False)]


class SelectionRule(Model):
    key: FactorKey
    mode: Literal['value', 'percentile'] = 'value'
    low: FiniteNumber | None = None
    high: FiniteNumber | None = None

    @model_validator(mode='after')
    def ordered(self):
        bounds = [v for v in (self.low, self.high) if v is not None]
        if self.mode == 'percentile' and any(v < 0 or v > 100 for v in bounds):
            raise ValueError('分位数须在 0～100 之间')
        if self.low is None and self.high is None:
            raise ValueError('条件至少需要一个边界')
        if self.low is not None and self.high is not None and self.low > self.high:
            raise ValueError('下限高于上限')
        return self


class UserFactor(Model):
    key: str = Field(pattern=r'^u_[0-9a-f]{12}$')
    name: str = Field(min_length=1, max_length=32)
    unit: str = Field(max_length=12)
    formula: str = Field(min_length=1, max_length=180)
    period: int = Field(ge=1, le=60)


class FactorChart(ReviewMarket):
    code: str = Field(pattern=r'^[0-9]{6}\.(SH|SZ|BJ)$')
    key: FactorKey
    custom: list[UserFactor] = Field(default_factory=list, max_length=12)


ReturnWindow = Literal['intraday', 'open_to_open']


class FactorResearch(Model):
    return_window: ReturnWindow = 'intraday'
    date_end: str = Field(pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
    count: Literal[20, 60, 120] = 20
    market: Literal['all', 'SH', 'SZ', 'BJ'] = 'all'
    key: FactorKey
    custom: list[UserFactor] = Field(default_factory=list, max_length=1)


class VolumeDetails(Model):
    # An omitted session opens the completed historical example for a saved watch.
    signal: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    example_end: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    group: Literal['reached', 'below'] = 'reached'
    page: int = Field(default=1, ge=1, le=10000)

    @field_validator('signal', 'example_end')
    @classmethod
    def valid_signal(cls, value):
        if value is not None:
            ReviewMarket.valid_date(value)
        return value


class VolumeComparison(ReviewMarket):
    mode: Literal['history', 'forward_v1'] = 'history'
    count: Literal[20, 60] = 20
    market: Literal['all', 'SH', 'SZ', 'BJ'] = 'all'
    environment: Literal['all', 'broad', 'narrow'] = 'all'
    momentum_min: FiniteNumber
    volume_cut: FiniteNumber
    detail: VolumeDetails | None = None

    @model_validator(mode='after')
    def fixed_horizon(self):
        if self.mode == 'forward_v1' and self.count != 20:
            raise ValueError('固定观察期为创建后的前 20 个交易日')
        if self.detail and not self.detail.signal and self.mode != 'forward_v1':
            raise ValueError('历史对照明细须指定信号日')
        if self.detail and self.detail.example_end and (self.detail.signal or self.detail.example_end >= self.date):
            raise ValueError('示例结束日仅用于创建日之前的历史示例')
        return self


class StockScreen(ReviewMarket):
    ranking_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    requested_only: bool = False
    return_window: ReturnWindow = 'intraday'
    market: Literal['all', 'SH', 'SZ', 'BJ'] = 'all'
    date: str = Field(default='', pattern=r'^(?:[0-9]{4}-[0-9]{2}-[0-9]{2})$')
    rules: list[SelectionRule] = Field(default_factory=list, max_length=16)
    match: Literal['all', 'any'] = 'all'
    custom: list[UserFactor] = Field(default_factory=list, max_length=18)
    environment: Literal['all', 'broad', 'narrow'] = 'all'
    show_environment: bool = False
    show_histogram: bool = False
    research_group: bool = False
    outcome: bool = False
    sort: FactorKey = 'amount'
    descending: bool = True
    page: int = Field(default=1, ge=1, le=100000)


class ObservationMetric(Model):
    market: Literal['99', '3', '2', '4'] | None = None
    mode: Literal['value', 'change', 'sum'] = 'value'
    days: int = Field(default=5, ge=1, le=60)
    window: int = Field(default=30, ge=1, le=60)
    top: int = Field(default=5, ge=1, le=100)


class IndexEvents(Model):
    start: str = Field(pattern=r'^20[0-9]{2}-[0-9]{2}-[0-9]{2}$')
    end: str = Field(pattern=r'^20[0-9]{2}-[0-9]{2}-[0-9]{2}$')
    index: Literal['1B0300', '1B0016', '1B0852', '1B0905']


class Observation(Model):
    month: str = Field(pattern=r'^(19[9][1-9]|20[0-9]{2})-(0[1-9]|1[0-2])$')
    index: str = Field(pattern=r'^[0-9A-Z]{6}$')
    market: Literal['99', '3', '2', '4'] = '99'
    settings: dict[str, ObservationMetric] = Field(default_factory=dict, max_length=26)
    include_top: bool = False
    include_turnover: bool = False
    include_fx: list[Annotated[str, Field(pattern=r'^fx_(USDIND|USDCNY|USDCNH|XAUUSD|EURUSD|GBPUSD|USDCAD|USDCHF|USDHKD|AUDUSD|USDJPY|USDSGD)$')]] = Field(default_factory=list, max_length=12)


class LiveBasis(Model):
    mode: Literal['value', 'change', 'sum']
    days: int = Field(ge=1, le=60)
    ready: bool
    total: str = Field(max_length=80, pattern=r'^[0-9]{1,30}(\.[0-9]{1,50})?$')


class ObservationLive(Model):
    date: str = Field(pattern=r'^20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$')
    basis: dict[Annotated[str, Field(pattern=r'^fx_(USDIND|USDCNY|USDCNH|XAUUSD|EURUSD|GBPUSD|USDCAD|USDCHF|USDHKD|AUDUSD|USDJPY|USDSGD)$')], LiveBasis] = Field(max_length=12)


class Page(Model):
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=50, ge=1, le=100)


class Tasks(Page):
    query: str = Field(default='', max_length=100)
    source: str = Field(default='', max_length=100)
    category: str = Field(default='', max_length=100)
    status: str = Field(default='', max_length=40)
    archived: bool = False


class Task(Model):
    ident: Identifier


class PreviewOrder(Model):
    field: Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')]
    direction: Literal['asc', 'desc']


class Preview(Task):
    view: Identifier
    filters: dict[Annotated[str, Field(max_length=20)], Annotated[str, Field(max_length=100)]] = Field(default_factory=dict, max_length=8)
    cursor: str = Field(default='null', max_length=262144)
    order: PreviewOrder | None = None


class Run(Task):
    fresh: bool = False


class Policy(Model):
    enabled: bool
    mode: Literal['manual', 'interval', 'daily']
    interval_seconds: int = Field(ge=1, le=2592000)
    daily_time: str
    request_retries: int = Field(ge=0, le=100)
    use_proxy: bool
    proxy_fallback: bool


    _normalize_times = field_validator("daily_time")(normalize_daily_time)


class SavePolicy(Task):
    policy: Policy


class Archive(Task):
    archived: bool


class Batch(Model):
    operation: Literal['start', 'stop']
    identifiers: list[Identifier] = Field(min_length=1, max_length=100)


class Records(Page):
    kind: Literal['collection', 'archives', 'errors'] = 'collection'
    project: str = Field(default='', max_length=100)


class ErrorDetail(Task):
    record_id: str = Field(min_length=1, max_length=256)


class ClearErrors(Task):
    record_ids: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(min_length=1, max_length=300)


class Events(Page):
    ident: Identifier
    run_id: str = Field(default='', max_length=100)
    unlinked: bool = False
    stage: Literal['', 'collection', 'archives', 'errors'] = ''


class SiteValues(Model):
    scaling_mode: Literal['auto', 'fixed']
    proxy_interval_ms: int = Field(ge=100, le=60000)
    min_interval_ms: int = Field(ge=100, le=60000)
    total_interval_ms: int = Field(ge=100, le=60000)
    max_concurrency: int = Field(ge=0, le=1024)
    max_rps: int = Field(ge=0, le=100)


class SiteSave(Model):
    name: Identifier
    values: SiteValues


class CenterKeySave(Model):
    center: str = Field(pattern=r'^[A-Za-z0-9_.-]{1,100}$')
    key_hex: str = Field(pattern=r'^[0-9A-Fa-f]{64}$')


class ResourceSave(Model):
    values: dict[str, int]


class Identity(Page):
    platform: Identifier


class IdentityCommand(Model):
    platform: Identifier
    action: Literal['start', 'stop']


class IdentityRecovery(Model):
    code: Identifier
    profile_id: Identifier


class Cancel(Model):
    request_id: Identifier


READS = {
    'review.market': ReviewMarket,
    'stocks.factors': Empty, 'stocks.research': FactorResearch, 'stocks.screen': StockScreen, 'stocks.chart': FactorChart,
    'stocks.compare_volume': VolumeComparison,
    'observation.catalog': Empty, 'observation.read': Observation, 'observation.live': ObservationLive,
    'observation.episodes': Empty, 'observation.climate': Empty, 'observation.themeDirectory': Empty, 'observation.theme': ThemeObservation,
    'observation.overseasPair': OverseasPair,
    'observation.episodeReturns': EpisodeReturns,
    'observation.stockCycles': StockCycles, 'observation.remainingReturns': Empty, 'observation.themeLive': Empty,
    'observation.events': IndexEvents, 'observation.cycles': Empty, 'observation.viewpoint': Empty,
    'preview.catalog': Task, 'preview.read': Preview,
    'session.handshake': Empty, 'health.read': Empty, 'tasks.list': Tasks, 'run.events': Events,
    'task.read': Task, 'collection.rules.read': Task, 'records.list': Records,
    'error.read': ErrorDetail, 'sites.list': Page, 'exits.read': Empty,
    'resources.read': Empty,
    'identities.catalog': Empty, 'identities.read': Identity,
}
WRITES = {
    'collection.policy.save': SavePolicy, 'collection.run': Run,
    'collection.pause': Task, 'collection.batch': Batch, 'collection.archive': Archive,
    'errors.clear': ClearErrors, 'sites.save': SiteSave,
    'exits.key.save': CenterKeySave, 'resources.save': ResourceSave, 'identity.service': IdentityCommand,
    'identity.yuanhang.recover': IdentityRecovery,
}
