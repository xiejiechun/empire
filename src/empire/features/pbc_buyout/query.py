"""Bounded browsing and an identity projection for source gap recovery."""

from datetime import date

from sqlalchemy import text

from empire.contracts.plugin import PluginManifest
from empire.features.pbc_buyout.dataset import COLUMNS, TABLE
from empire.plugins.infra.query_order import column_fields, ordered_page


class BuyoutQuery:
    manifest = PluginManifest(
        "data.pbc_buyout",
        "央行买断式逆回购查询",
        requires=("mysql.store",),
        provides=("pbc_buyout.query",),
    )

    async def start(self, context):
        self.mysql = context.get("mysql.store")
        await self.mysql.require_schema(
            {TABLE: {*COLUMNS, "version_observed_at"}}, {TABLE: ["notice_id", "term_months"]}
        )
        return {"pbc_buyout.query": self}

    async def directory(self):
        def read():
            with self.mysql.read_engine.connect() as conn:
                return dict(conn.execute(text(f"SELECT notice_id,notice_url FROM {TABLE}")).all())

        return await self.mysql.read(read)

    async def browse(self, start="", end="", after=None, limit=50, order=None):
        clauses, params = [], {}
        for value, op, key in ((start, ">=", "start"), (end, "<=", "end")):
            if value:
                params[key] = date.fromisoformat(value)
                clauses.append("operation_on" + op + ":" + key)
        if start and end and start > end:
            raise ValueError("结束日期早于开始日期")
        relation = f"SELECT {','.join(COLUMNS)} FROM {TABLE}"
        if clauses:
            relation += " WHERE " + " AND ".join(clauses)

        def read():
            with self.mysql.read_engine.connect() as conn:
                rows, cursor = ordered_page(
                    conn,
                    relation,
                    params,
                    order=order or {"field": "operation_on", "direction": "desc"},
                    fields=column_fields(COLUMNS),
                    identity=("notice_id", "term_months"),
                    after=after,
                    limit=limit,
                )
                return dict(rows=rows, next=cursor)

        return await self.mysql.read(read)

    def health(self):
        return {"status": "ok" if getattr(self, "mysql", None) else "stopped"}

    async def stop(self):
        self.mysql = None
