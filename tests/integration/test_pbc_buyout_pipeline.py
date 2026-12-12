"""Archive two tender shapes through collection, stream confirmation and formal query."""

import asyncio
import os

import pytest

from empire.bootstrap import build_manager
from empire.core.config import load_config
from empire.features.pbc_buyout.source import BASE
from empire.plugins.infra.routing import PROXY_FALLBACK, USE_PROXY

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("EMPIRE_INTEGRATION") != "1", reason="independent SQL"),
]


async def test_tender_archive(monkeypatch):
    manager = build_manager(load_config())
    targets = {
        "2025-1": (BASE + "5733750/index.html", "公开市场买断式逆回购招标公告 [2025]第1号"),
        "2026-22": (
            BASE + "2026111316452296143/index.html",
            "公开市场买断式逆回购招标公告 [2026]第22号",
        ),
    }

    async def sample():
        return targets

    async def fixture_html(url, parse, reservation=None):
        item = "2026-22" if url == targets["2026-22"][0] else "2025-1"
        title = targets[item][1]
        op, term, signed = (
            (
                "2026年11月16日",
                "6个月（180天），到期日为2027年5月15日（遇节假日顺延）",
                "2026年11月13日",
            )
            if item == "2026-22"
            else ("2025年6月6日", "3个月（91天）", "2025年6月6日")
        )
        return parse(
            f"<h2>{title}</h2><p>{op}，中国人民银行将开展2000亿元买断式逆回购操作，期限为{term}。</p><p>中国人民银行公开市场业务操作室{signed}</p>".encode()
        )

    try:
        await manager.start("collector.pbc_buyout")
        collector = manager.registry.get("collector.pbc_buyout")
        monkeypatch.setattr(collector, "directory", sample)
        if os.getenv("EMPIRE_PBC_SAMPLE") != "1":
            monkeypatch.setattr(collector, "parsed", fixture_html)
        USE_PROXY.set(True)
        PROXY_FALLBACK.set(True)
        async with asyncio.timeout(60):
            await collector.execute()
            await collector.execute(baseline_revision=await collector.checkpoint_revision())
        result = (await collector.query.browse())["rows"]
        assert [(r["notice_id"], str(r["nominal_due_on"])) for r in result] == [
            ("2026-22", "2027-05-15"),
            ("2025-1", "2025-09-05"),
        ]
        assert result[1]["announced_due_on"] is None
        redis = manager.registry.get("redis.store")
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await manager.shutdown()
