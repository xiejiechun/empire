"""Source planning from SQL proofs; UI reads never start collection."""

from datetime import datetime

from sqlalchemy import text

from empire.contracts.plugin import PluginManifest
from empire.contracts.preparation import PreparationContribution
from empire.core.time import CHINA
from empire.features.etf_fundamentals.adjustment_contract import (
    CONTRACT,
    PROJECT,
    TABLES,
)
from empire.features.etf_fundamentals.contract import START, day
from empire.features.etf_fundamentals.planning import scope
from empire.plugins.infra.collection_state import read_state


class AdjustmentQuery:
    manifest = PluginManifest(
        "data.etf_adjustments",
        "ETF折算与计价依据查询",
        requires=("mysql.store", "yuanhang.etfs.query"),
        provides=("etf.adjustments.query",),
    )

    def __init__(self, namespace="empire", archive_settings=None):
        self.namespace, self.mysql = namespace, None
        self.archive_settings = dict(archive_settings or {})
        self.preparation = (
            PreparationContribution(
                "etf_adjustments",
                "etf.adjustments.query",
                "ttjj",
                PROJECT,
                PROJECT + "-v1",
                "etf.adjustment.range",
                "collector.ttjj_etf_adjustments",
                ("tests/test_etf_adjustment_source.py", "tests/test_etf_adjustment_math.py"),
                ("tests/integration/test_etf_adjustment_archive.py",),
                method="check",
                scoped=True,
            ),
        )

    async def start(self, context):
        from empire.plugins.infra.schema_manifest import schema_contract

        self.context = context
        self.mysql, self.directory = context.get("mysql.store"), context.get("yuanhang.etfs.query")
        await self.mysql.require_schema(*schema_contract(TABLES))
        return {"etf.adjustments.query": self}

    async def read(self, operation):
        def run():
            with self.mysql.read_engine.begin() as conn:
                return operation(conn)

        return await self.mysql.read(run)

    async def plan(self, *, codes=None, start=None, end=None, fresh=False):
        catalog = await self.directory.catalog(codes)

        def run(conn):
            last, _ = scope(conn, end)
            first = day(start or START)
            if not START <= first <= last:
                raise ValueError("ETF折算范围无效")
            if codes is not None and len(catalog) > 64:
                raise ValueError("ETF显式核验每批最多64个完整证券")
            heads = {
                (r["unified_code"], r["event_year"]): r
                for r in conn.execute(
                    text(
                        "SELECT unified_code,event_year,verified_through,contract_version FROM etf_share_event_year ORDER BY unified_code,event_year LIMIT 150001"
                    )
                ).mappings()
            }
            if len(heads) > 150000:
                raise ValueError("ETF事件覆盖超过声明容量")
            units, history = [], []
            current_year = int(last[:4])
            state = read_state(conn, self.namespace, PROJECT, "ttjj")
            for record in catalog:
                code = record["code"]
                for year in range(current_year, int(first[:4]) - 1, -1):
                    unit = dict(
                        code=code,
                        start=max(START, f"{year}-01-01"),
                        through=min(last, f"{year}-12-31"),
                    )
                    head = heads.get((code, year))
                    if start is not None or year == current_year:
                        units.append(unit)
                    elif (
                        fresh
                        or head is None
                        or head["contract_version"] != CONTRACT
                        or head["verified_through"].isoformat() != unit["through"]
                    ):
                        history.append(("", -year, code, unit))
                    else:
                        observed = (
                            state.get("units", {})
                            .get(code, {})
                            .get("years", {})
                            .get(str(year), {})
                            .get("observed", "")
                        )
                        if observed[:7] != datetime.now(CHINA).strftime("%Y-%m"):
                            history.append((observed, -year, code, unit))
            return units + [entry[3] for entry in sorted(history, key=lambda entry: entry[:3])[:16]]

        return await self.read(run)

    async def documents(self, code, year):
        from empire.features.etf_fundamentals.adjustment_cache import documents

        return await documents(self, code, year)

    async def stop(self):
        self.mysql = None

    def health(self):
        return dict(status="ok" if self.mysql else "stopped")

    async def browse(self, **kwargs):
        from empire.features.etf_fundamentals.adjustment_browse import browse

        return await browse(self, **kwargs)

    async def detail(self, key, kind="events"):
        from empire.features.etf_fundamentals.adjustment_browse import detail

        return await detail(self, key, kind)

    async def check(self, request=None):
        from empire.features.etf_fundamentals.adjustment_preparation import checks

        return await checks(self, request)
