"""Indexed daily coverage and bounded intraday drill-down."""
import json
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import text

from empire.contracts.plugin import PluginManifest
from empire.features.commodity import latest, query
from empire.features.us_ai import contract, minute_dataset, minutes
from empire.plugins.infra.query_order import column_fields, ordered_page


class MinuteQuery:
    manifest = PluginManifest("data.us_ai_minutes", "美股分时查询", requires=("mysql.store",),
                              provides=("us_ai.minutes.query",))

    async def start(self, context):
        self.mysql = context.get("mysql.store")
        await self.mysql.require_schema(minute_dataset.TABLES, minute_dataset.KEYS)
        return {self.manifest.provides[0]: self}

    async def stop(self):
        self.mysql = None

    def health(self):
        return {"status": "ok" if self.mysql else "stopped"}

    async def read(self, operation):
        def run():
            with self.mysql.read_engine.connect() as conn:
                return operation(conn)
        return await self.mysql.read(run)

    async def plan(self, through, codes, fresh):
        def read(conn):
            result = []
            for code in codes:
                days = conn.execute(text(
                    "SELECT p.trade_date,m.frame_count FROM us_ai_daily_price p "
                    "LEFT JOIN us_ai_minute_day m USING(unified_code,trade_date) "
                    "WHERE p.unified_code=:code AND p.trade_date BETWEEN :start AND :end "
                    "AND p.volume>0 ORDER BY p.trade_date DESC"),
                    dict(code=contract.identity(code), start=minutes.FIRST, end=through)).all()
                if not days:
                    raise ValueError(f"{code} 缺少交易日期，请先采集美股日K")
                result.extend((day, code) for i, (day, size) in enumerate(days)
                              if fresh or i < 2 or size != minutes.CLOSE - minutes.OPEN + 1)
            return sorted(result, reverse=True)
        return await self.read(read)

    async def browse(self, code="", start="", end="", after=None, limit=50, order=None):
        params, filters = {}, []
        if code:
            params["code"] = query.lookup(code, contract)
            filters.append("unified_code=:code")
        for name, value, op in (("start", start, ">="), ("end", end, "<=")):
            if value:
                params[name] = date.fromisoformat(value)
                filters.append(f"trade_date{op}:{name}")
        fields = ("unified_code", "trade_date", "frame_count", "version_observed_at")
        relation = f"SELECT {','.join(fields)} FROM us_ai_minute_day"
        if filters:
            relation += " WHERE " + " AND ".join(filters)

        def page(conn):
            rows, cursor = ordered_page(conn, relation, params, fields=column_fields(fields),
                                        order=order or dict(field="trade_date", direction="desc"),
                                        identity=fields[:2], after=after, limit=limit)
            return dict(rows=rows, next=cursor)
        return await self.read(page)

    async def ticks(self, security, day, after=None, limit=50):
        def read(conn):
            row = conn.execute(text("SELECT frames,content_hash FROM us_ai_minute_day "
                                    "WHERE unified_code=:code AND trade_date=:day"),
                               dict(code=query.lookup(security, contract), day=date.fromisoformat(day))).first()
            return minutes.details(minutes.unpack(*row) if row else [], after, limit)
        return await self.read(read)


class LatestQuery(latest.LatestQuery):
    market = contract
    manifest = PluginManifest("data.us_ai_latest", "美股AI核心股盘中查询",
                              requires=("redis.store",), provides=("us_ai.latest.query",))

    def minute_key(self, day):
        return f"{self.store.prefix}:us_ai:minutes:{day}"

    async def save_minutes(self, day, rows, observed):
        if set(rows) != set(contract.PRODUCTS):
            raise ValueError("美股分时证券集合不完整")
        return await self.store.client.eval(latest.SAVE, 1, self.minute_key(day), observed,
                                            json.dumps(rows, separators=(",", ":")))

    async def intraday(self, code="", order=None):
        day = minutes.local_time(datetime.now(UTC)).date()
        body = await self.store.client.hget(self.minute_key(day), "rows")
        data = json.loads(body) if body else {}
        wanted = query.lookup(code, contract) if code else None
        rows = [dict(unified_code=contract.identity(symbol), trade_date=day.isoformat(),
                     frame_count=len(points), latest=points[-1][1])
                for symbol, points in data.items() if not wanted or contract.identity(symbol) == wanted]
        if order:
            field = order["field"]
            present = [row for row in rows if row[field] is not None]
            present.sort(key=lambda row: Decimal(row[field]) if field == "latest" else row[field],
                         reverse=order["direction"] == "desc")
            rows = present + [row for row in rows if row[field] is None]
        return dict(rows=rows, next=None, total=len(rows))

    async def ticks(self, security, day, after=None, limit=50):
        code = query.lookup(security, contract)[4:]
        body = await self.store.client.hget(self.minute_key(date.fromisoformat(day)), "rows")
        points = json.loads(body)[code] if body else []
        return minutes.details(points, after, limit)
