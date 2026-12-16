import os
from datetime import date, datetime

import pytest
from sqlalchemy import text

from empire.bootstrap import build_manager
from empire.core.config import load_config
from empire.desktop_bridge.preview import read
from empire.features.us_ai import contract, minute_tasks, minutes
from empire.plugins.infra.routing import PROXY_FALLBACK, USE_PROXY
from tests.test_us_ai_minutes import response

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get("EMPIRE_INTEGRATION") != "1", reason="isolated MySQL required")]


async def test_minute_archive_and_redis_only_preview(monkeypatch):
    manager = build_manager(load_config())
    days = [date(2026, 12, 11), date(2021, 1, 4)]
    gap = False
    value = 101
    real = os.getenv("EMPIRE_US_MINUTE_SAMPLE") == "1"
    calls = []

    async def exchange(http, session, query, decode, **kwargs):
        day = next(d for d in days if d.strftime("%Y%m%d").encode() in query)
        calls.append(day)
        if gap and day == days[0]:
            raise minute_tasks.EmptyHistoryResponse(1, 207)
        return await decode(response(day, price=value), minutes.MAX_BYTES, lambda size: None)

    async def authenticated(task, operation, *, reservation):
        return await operation(None, reservation=reservation)

    if not real:
        monkeypatch.setattr(minute_tasks, "authenticated", authenticated)
        monkeypatch.setattr(minute_tasks, "request", exchange)
    proxy = USE_PROXY.set(True)
    fallback = PROXY_FALLBACK.set(True)
    try:
        await manager.start("collector.us_ai_minutes")
        daily = manager.registry.get("collector.us_ai_minutes")
        daily.selected_codes = ["AMD"]
        redis = manager.registry.get("redis.store")
        with daily.query.mysql.engine.begin() as conn:
            conn.execute(text("INSERT INTO us_ai_daily_price (unified_code,trade_date,volume) "
                              "VALUES ('UNQQAMD',:day,1)"), [dict(day=d) for d in days])
        for i in range(1 if real else 3):
            if i == 2:
                value = 102
                await redis.client.delete(daily.ingest._checkpoint_key(daily.job_key))
            result = await daily.execute(baseline_revision=await daily.checkpoint_revision())
            assert result["collected"] == 782 and result["phase"] == "complete"
            assert await redis.client.xlen(redis.stream) == 0
            page = await read(manager.registry, daily.project_id, "minutes", {"code": "AMD"})
            assert [row["trade_date"] for row in page["rows"]] == list(map(str, days))
            for day in days:
                points = (await read(manager.registry, daily.project_id, "minutes:detail",
                                     dict(code="UNQQAMD", day=str(day))))["rows"]
                assert len(points) == 391 and points[0]["clock"] == "09:30" and points[-1]["clock"] == "16:00"
                if real:
                    print(day, points[-1], result["network_costs"])
                    assert points[-1]["latest"] == ("419.665" if day == days[0] else "92.3")
                else:
                    assert points[-1]["latest"] == str(value)
        if real:
            return
        assert calls.count(days[0]) == calls.count(days[1]) == 3
        gap = True
        with pytest.raises(minute_tasks.CollectionSourceGap):
            await daily.execute(baseline_revision=await daily.checkpoint_revision())
        assert await redis.client.xlen(redis.stream) == 0
        assert len((await daily.query.browse())["rows"]) == 2
        gap = False
        repaired = await daily.execute(baseline_revision=await daily.checkpoint_revision())
        assert repaired["phase"] == "complete" and repaired["gaps"] == 0
        await manager.start("collector.us_ai_live")
        live = manager.registry.get("collector.us_ai_live")
        clock = datetime(2026, 12, 11, 9, 31)
        monkeypatch.setattr(minutes, "local_time", lambda observed: clock)

        async def sample(task, unit, *, reservation, last):
            assert unit[0] == clock.date() and last == 571
            return clock, [[570, "5", "10", "50"], [571, "6", "11", "56"]]

        monkeypatch.setattr(minute_tasks, "fetch", sample)
        rows = {c: dict(unified_code=contract.identity(c)) for c in contract.PRODUCTS}
        await live.publish_live(rows, "2026-12-11T14:31:00.000000+00:00")
        key = live.query.minute_key(clock.date())
        assert 604790 <= await redis.client.ttl(key) <= 604800
        assert await redis.client.xlen(redis.stream) == 0
        page = await read(manager.registry, live.project_id, "minutes", {"code": "AMD"})
        assert page["rows"][0]["frame_count"] == 2
        points = await read(manager.registry, live.project_id, "minutes:detail",
                            dict(code="UNQQAMD", day=str(clock.date())))
        assert points["rows"][-1]["latest"] == "6"
    finally:
        await manager.shutdown()
        PROXY_FALLBACK.reset(fallback)
        USE_PROXY.reset(proxy)
