"""Bounded coverage planning and indexed desktop reads."""

from datetime import date, timedelta

from sqlalchemy import text

from empire.contracts.plugin import PluginManifest
from empire.features.commodity import contract
from empire.features.commodity.contract import day
from empire.plugins.infra.query_order import column_fields, ordered_page


class PriceQuery:
    market = contract
    # An overlapping confirmed source day can identify a quiet instrument.
    coverage_overlap = False
    manifest = PluginManifest(
        "data.commodity_daily",
        "环球商品日线查询",
        requires=("mysql.store",),
        provides=("commodity.daily.query",),
    )

    async def start(self, context):
        self.mysql = context.get("mysql.store")
        await self.mysql.require_schema(self.market.TABLES, self.market.KEYS)
        return {self.manifest.provides[0]: self}

    async def plans(self, codes, through, fresh):
        def read():
            with self.mysql.read_engine.connect() as conn:
                heads = (
                    conn.execute(
                        text(
                            "SELECT unified_code,quote_year,origin_date,verified_through "
                            f"FROM {self.market.YEAR} ORDER BY unified_code,quote_year"
                        )
                    )
                    .mappings()
                    .all()
                )
            result = {}
            for code in codes:
                rows = {
                    h["quote_year"]: h
                    for h in heads
                    if h["unified_code"] == self.market.identity(code)
                }
                if fresh or not rows:
                    result[code] = (self.market.START, None)
                    continue
                origin = min(r["origin_date"] for r in rows.values())
                first = max(origin, date.fromisoformat(through) - timedelta(days=29))
                for year in range(origin.year, date.fromisoformat(through).year + 1):
                    head = rows.get(year)
                    if head is None:
                        first = min(first, max(origin, date(year, 1, 1)))
                        break
                    if head["verified_through"] < min(
                        date(year, 12, 31), date.fromisoformat(through)
                    ):
                        next_day = head["verified_through"] + timedelta(
                            days=0 if self.coverage_overlap else 1
                        )
                        first = min(first, next_day)
                        break
                result[code] = (first.isoformat(), origin.isoformat())
            return result

        return await self.mysql.read(read)

    async def browse(self, code="", start="", end="", after=None, limit=50, order=None):
        params, conditions = {}, []
        if code:
            params["code"] = lookup(code, self.market)
            conditions.append("unified_code=:code")
        for key, value, op in [("start", start, ">="), ("end", end, "<=")]:
            if value:
                params[key] = day(value)
                conditions.append("trade_date" + op + ":" + key)
        labels = (
            "CASE unified_code "
            + " ".join(
                f"WHEN '{self.market.identity(s)}' THEN '{p[2]}'"
                for s, p in self.market.PRODUCTS.items()
            )
            + " END AS name"
        )
        relation = (
            "SELECT *, "
            + labels
            + f" FROM {self.market.PRICE}"
            + (" WHERE " + " AND ".join(conditions) if conditions else "")
        )

        def read():
            with self.mysql.read_engine.connect() as conn:
                rows, cursor = ordered_page(
                    conn,
                    relation,
                    params,
                    order=order or dict(field="trade_date", direction="desc"),
                    fields=column_fields(self.market.TABLES[self.market.PRICE] | {"name"}),
                    identity=("unified_code", "trade_date"),
                    after=after,
                    limit=limit,
                )
                return dict(rows=rows, next=cursor)

        return await self.mysql.read(read)

    async def stop(self):
        self.mysql = None

    def health(self):
        return {"status": "ok" if self.mysql else "stopped"}


def lookup(value, market=contract):
    for code in market.PRODUCTS:
        if value.casefold() in (code.casefold(), market.identity(code).casefold()):
            return market.identity(code)
    raise ValueError("未知环球商品代码")
