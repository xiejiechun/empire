import os
from unittest.mock import patch

import pytest

from empire.bootstrap import build_manager
from empire.core.config import load_config
from empire.features.commodity import native
from empire.features.us_ai.contract import PRODUCTS, identity

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("EMPIRE_INTEGRATION") != "1", reason="independent SQL"),
]


async def test_daily_archive_recovery_revision_and_complete_live_snapshot(monkeypatch):
    from datetime import datetime

    from empire.features.us_ai import minutes

    monkeypatch.setattr(minutes, "local_time", lambda instant: datetime(2026, 12, 13, 10))
    m = build_manager(load_config())
    value = "6.12"
    calls = []

    async def fetch(c, codes, *, first=None, last=None, reservation=None):
        calls.append((codes, first, last))
        if first is None:
            return {
                x: dict(
                    name=PRODUCTS[x][2],
                    symbol=x,
                    unified_code=identity(x),
                    open="5",
                    latest=value,
                    high="6",
                    low="4",
                    reference_price="5",
                    volume="0",
                    amount=None,
                )
                for x in codes
            }
        return [
            ["2026-11-25", "23.97", "23.91", "24.1", "24.03", "3102", None],
            ["2026-11-27", "5", "6", "4", value, "0", None],
        ]

    monkeypatch.setattr(native, "fetch", fetch)
    from empire.features.us_ai import contract

    monkeypatch.setattr(contract, "cutoff", lambda obs: "2026-11-27")
    try:
        await m.start("collector.us_ai_daily")
        daily = m.registry.get("collector.us_ai_daily")
        daily.selected_codes = ["NVDA"]
        redis = m.registry.get("redis.store")
        for i in range(3):
            if i == 2:
                value = "5.7"
                # The integration fixture owns this namespace. Recover from SQL after loss.
                await redis.client.delete(daily.ingest._checkpoint_key(daily.job_key))
            revision = await daily.checkpoint_revision()
            assert (await daily.execute(baseline_revision=revision))["phase"] == "complete"
            page = await daily.query.browse(code="NVDA")
            assert len(page["rows"]) == 2 and str(page["rows"][0]["close"]).rstrip("0") == value
            assert "UNQQNVDA 2026-11-25（最高价低于最低价）" in page["message"]
            assert ("UNQQNVDA 2026-11-27（收盘价超界）" in page.get("message", "")) == (i < 2)
            assert page["rows"][0]["open"] == 5 and page["rows"][1]["amount"] is None
            assert await redis.client.xlen(redis.stream) == 0
        assert calls[0][1] == "1900-01-01" and calls[1][1] == "2026-11-25"
        await m.start("collector.us_ai_live")
        live = m.registry.get("collector.us_ai_live")
        with patch.object(
            live.ingest, "publish_page", side_effect=AssertionError("live entered archive")
        ):
            assert (await live.execute())["collected"] == 12
        result = await live.query.browse()
        assert {r["unified_code"] for r in result["rows"]} == {identity(c) for c in PRODUCTS}

        assert len([call for call in calls if call[1] is None]) == 2

        async def fail_group(c, codes, **kwargs):
            if "TSM" in codes:
                raise ValueError("market unavailable")
            return await fetch(c, codes, **kwargs)

        monkeypatch.setattr(native, "fetch", fail_group)
        with pytest.raises(ValueError, match="market unavailable"):
            await live.execute()
        assert await live.query.browse() == result
        assert await redis.client.xlen(redis.stream) == 0
    finally:
        await m.shutdown()
