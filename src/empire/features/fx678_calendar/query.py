"""Index-backed calendar browsing and gap recovery."""

from datetime import date

from sqlalchemy import text

from empire.contracts.plugin import PluginManifest
from empire.features.fx678_calendar.dataset import ACTIVE, COLUMNS, TABLE, WEEKS
from empire.plugins.infra.query_order import column_fields, ordered_page
from empire.plugins.infra.schema_manifest import schema_contract


class CalendarQuery:
    manifest = PluginManifest(
        "data.fx678_calendar",
        "汇通财经周历查询",
        requires=("mysql.store",),
        provides=("fx678_calendar.query",),
    )

    async def start(self, context):
        self.mysql = context.get("mysql.store")
        await self.mysql.require_schema(*schema_contract((TABLE, WEEKS)))
        return {"fx678_calendar.query": self}

    async def chart(self, first, end):
        from .chart import chart_events

        return await self.mysql.read(chart_events, self.mysql.read_engine, first, end)

    async def weeks(self, verify_rows=False):
        sql = f"SELECT week_start FROM {WEEKS}"
        if verify_rows:
            sql = (
                f"SELECT w.week_start FROM {WEEKS} w LEFT JOIN {TABLE} e "
                "ON e.week_start=w.week_start AND e.row_no BETWEEN 1 AND w.row_count "
                "GROUP BY w.week_start,w.row_count HAVING COUNT(e.row_no)=w.row_count"
            )

        def read():
            with self.mysql.read_engine.connect() as conn:
                return set(conn.execute(text(sql)).scalars())

        return await self.mysql.read(read)

    async def browse(self, start="", end="", after=None, limit=50, order=None, category=None):
        params, clauses = {}, []
        if category is not None:
            if category not in ("data", "event", "holiday"):
                raise ValueError("栏目无效")
            params["category"] = category
            clauses.append("e.category=:category")
        day_field = (
            "e.week_start"
            if category == "holiday"
            else "e.event_date"
            if category
            else "COALESCE(e.event_date,e.week_start)"
        )
        for key, val, op in (("start", start, ">="), ("end", end, "<=")):
            if val:
                params[key] = date.fromisoformat(val)
                clauses.append(f"{day_field}{op}:{key}")
        fields = ("week_start", "row_no", *COLUMNS)
        relation = "SELECT " + ",".join(f"e.`{k}`" for k in fields) + " " + ACTIVE
        if clauses:
            relation += " WHERE " + " AND ".join(clauses)

        def read():
            with self.mysql.read_engine.connect() as conn:
                rows, cursor = ordered_page(
                    conn,
                    relation,
                    params,
                    order=order or {"field": "week_start", "direction": "desc"},
                    fields=column_fields(fields),
                    identity=("week_start", "row_no"),
                    after=after,
                    limit=limit,
                )
                return dict(rows=rows, next=cursor)

        return await self.mysql.read(read)

    def health(self):
        return {"status": "ok" if getattr(self, "mysql", None) else "stopped"}

    async def stop(self):
        self.mysql = None
