import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace

import pytest

from empire.bootstrap import build_manager
from empire.core.config import load_config
from empire.features.fx678_calendar import collector as module
from empire.features.fx678_calendar.source import START, weekly_url
from tests.test_fx678_calendar import sample

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("EMPIRE_INTEGRATION") != "1", reason="independent MySQL"),
]


async def test_week_to_archive_and_query(monkeypatch):
    m = build_manager(load_config())
    week = START
    title = "中国人民银行公布贷款市场报价利率LPR。"
    row = (
        '<tr><td>09:00</td><td>中国</td><td>---</td><td><img src="/star_3.png"></td><td>'
        + title
        + "</td></tr>"
    )

    def edition(body):
        return sample(week).replace("<tr><td>暂无财经大事</td></tr>".encode(), body.encode(), 1)

    body = edition(row)
    calls = []

    async def request(method, url, **opts):
        calls.append(url)
        return SimpleNamespace(
            content=sample(week + timedelta(days=7)) if url == weekly_url(week) else body,
            status_code=200,
            close=lambda: None,
        )

    try:
        await m.start("pipeline.archive")
        await m.start("collector.fx678_calendar")
        collector = m.registry.get("collector.fx678_calendar")
        monkeypatch.setattr(collector.http, "request", request)
        monkeypatch.setattr(module, "plan", lambda *args: ([week.isoformat()], None))

        async def execute():
            await asyncio.wait_for(
                collector.execute(baseline_revision=await collector.checkpoint_revision()), 40
            )
            assert (
                await m.registry.get("redis.store").client.xlen(
                    m.registry.get("redis.store").stream
                )
                == 0
            )
            assert await collector.query.weeks() == {week}
            return (await collector.query.browse())["rows"]

        for _ in range(2):
            rows = await execute()
            assert len(rows) == 1 and rows[0]["title"] == title
            assert len(await collector.query.chart(week, week)) == 1
        assert await collector.query.weeks(verify_rows=True) == {week}
        assert (await collector.query.browse(category="holiday"))["rows"] == []
        body = edition(row.replace(title, "另一项财经大事。"))
        assert (await execute())[0]["title"] == "另一项财经大事。"
        body = sample(week)
        assert await execute() == []
        assert calls == [weekly_url(week), weekly_url(week + timedelta(days=2))] * 4
    finally:
        await m.shutdown()
