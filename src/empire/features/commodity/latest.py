"""One atomic snapshot of the nine commodities, versioned by start of sampling."""

import json
from datetime import datetime

from empire.contracts.plugin import PluginManifest
from empire.features.commodity import contract
from empire.features.commodity.contract import LIVE_FIELDS
from empire.features.commodity.query import lookup

SAVE = """
local old=redis.call('HGET',KEYS[1],'observed_at')
if old and old>=ARGV[1] then return 0 end
redis.call('HSET',KEYS[1],'observed_at',ARGV[1],'rows',ARGV[2])
redis.call('EXPIRE',KEYS[1],604800)
return 1
"""


class LatestQuery:
    market = contract
    manifest = PluginManifest(
        "data.commodity_latest",
        "环球商品盘中查询",
        requires=("redis.store",),
        provides=("commodity.latest.query",),
    )

    async def start(self, context):
        self.store = context.get("redis.store")
        self.key = f"{self.store.prefix}:{self.market.LATEST_KEY}"
        return {self.manifest.provides[0]: self}

    async def save(self, rows, observed):
        if set(rows) != set(self.market.PRODUCTS) or any(
            rows[c]["unified_code"] != self.market.identity(c) for c in rows
        ):
            raise ValueError("商品快照不完整")
        return await self.store.client.eval(
            SAVE, 1, self.key, observed, json.dumps(rows, ensure_ascii=False, allow_nan=False)
        )

    async def browse(self, code="", order=None):
        stamp, body = await self.store.client.hmget(self.key, ["observed_at", "rows"])
        result = []
        if body:
            if len(body) > 32768:
                raise ValueError("商品快照超限")
            rows = json.loads(body)
            observed = datetime.fromisoformat(stamp.decode() if isinstance(stamp, bytes) else stamp)
            wanted = lookup(code, self.market) if code else None
            result = [
                {**rows[c], "observed_at": observed.isoformat()}
                for c in self.market.PRODUCTS
                if not wanted or self.market.identity(c) == wanted
            ]
            if order:
                from decimal import Decimal

                field = order["field"]
                if field not in result[0] or order["direction"] not in ("asc", "desc"):
                    raise ValueError("商品排序字段无效")
                result.sort(
                    key=lambda r: (
                        r[field] is None,
                        Decimal(r[field])
                        if field in {*LIVE_FIELDS.values(), "change", "change_percent"}
                        and r[field] is not None
                        else r[field],
                    ),
                    reverse=order["direction"] == "desc",
                )
        return dict(rows=result, total=len(result), next=None)

    async def stop(self):
        self.store = None

    def health(self):
        return {"status": "ok" if self.store else "stopped"}
