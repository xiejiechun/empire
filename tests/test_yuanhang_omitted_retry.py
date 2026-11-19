"""Validated field omissions use one budget; arbitrary bad responses do not."""

from datetime import date
from unittest.mock import AsyncMock

import pytest

from empire.features.yuanhang import collector as module
from empire.sources.yuanhang_history import IncompleteFinancialHistory
from tests.test_yuanhang_collector import collector


def omission():
    return IncompleteFinancialHistory(
        "600725.SH", date(2016, 12, 29), first_source_date=date(1996, 7, 2), point_count=41
    )


async def test_omitted_field_retries_other_ready_node_and_fresh_connection(monkeypatch):
    c = collector(monkeypatch)
    c.financial = True
    c.request_retries = 2
    error = omission()
    native = AsyncMock(side_effect=[error, "complete"])
    lookup = AsyncMock(side_effect=error)
    monkeypatch.setattr(module, "fetch_history", native)
    monkeypatch.setattr(module, "resolve_empty", lookup)
    assert await c.fetch(("600725.SH", "node001", "2026-11-18")) == "complete"
    assert [call.args[1].proxy_code for call in native.await_args_list] == ["node001", "node002"]
    assert [call.kwargs["fresh_connection"] for call in native.await_args_list] == [False, True]
    assert c.stats["financial_omitted_retries"] == 1
    lookup.assert_awaited_once()


@pytest.mark.parametrize("budget", [0, 2])
async def test_exhaustion_preserves_typed_omission_and_checks_listing_once(monkeypatch, budget):
    c = collector(monkeypatch)
    c.financial = True
    c.request_retries = budget
    native = AsyncMock(side_effect=lambda *a, **kw: (_ for _ in ()).throw(omission()))

    async def lookup(*args, **kwargs):
        raise kwargs["cause"]

    lookup = AsyncMock(side_effect=lookup)
    monkeypatch.setattr(module, "fetch_history", native)
    monkeypatch.setattr(module, "resolve_empty", lookup)
    with pytest.raises(IncompleteFinancialHistory) as caught:
        await c.fetch(("600725.SH", "node001", "2026-11-18"))
    assert native.await_count == budget + 1
    lookup.assert_awaited_once()
    assert (
        caught.value.point_count == 41
        and caught.value.yuanhang_diagnostics["remaining_retries"] == 0
    )


async def test_prelisting_deferred_does_not_retry_and_malformed_response_still_fails(monkeypatch):
    c = collector(monkeypatch)
    c.financial = True
    native = AsyncMock(side_effect=omission())
    lookup = AsyncMock(return_value="verified-deferred")
    monkeypatch.setattr(module, "fetch_history", native)
    monkeypatch.setattr(module, "resolve_empty", lookup)
    assert await c.fetch(("600725.SH", "node001", "2026-11-18")) == "verified-deferred"
    assert native.await_count == 1
    native.reset_mock()
    native.side_effect = ValueError("bad frame")
    lookup.reset_mock()
    with pytest.raises(ValueError, match="bad frame"):
        await c.fetch(("600725.SH", "node001", "2026-11-18"))
    assert native.await_count == 1
    lookup.assert_not_called()
