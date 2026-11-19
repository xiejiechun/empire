"""Prelisting evidence uses the shared PDF path without inventing daily facts."""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import text

from empire.contracts.collector import CollectionSourceGap
from empire.contracts.download import FilePolicy
from empire.features.yuanhang_etf.contract import LATEST_FIELDS
from empire.features.yuanhang_etf.native import latest
from empire.features.yuanhang_etf.price_collector import PriceCollector
from empire.sources.yuanhang_wire import EmptyHistoryResponse
from tests.etf_pdf_fixture import pdf_bytes
from tests.integration.test_yuanhang_etf_archive import etfs, pytestmark  # noqa: F401
from tests.test_etf_listing_proof import CODE, NOTICE, TEXT, page
from tests.test_yuanhang_etf import CATALOG, ROWS, packet


async def test_listing_pdf_defers_only_missing_security_and_siblings_archive(
    etfs, monkeypatch, tmp_path  # noqa: F811
):
    manager, catalog, prices, _, store, _ = etfs
    entries = [CATALOG[1], dict(code=CODE, name="电网设备ETF天弘", native_market="USHJ")]
    catalog.authenticated = AsyncMock(return_value=entries)
    await catalog.execute(fresh=True)
    prices.query.scope = AsyncMock(return_value=("2026-11-18", ["2026-11-18"]))
    prices.fetch = PriceCollector.fetch.__get__(prices)
    fields = (5, 55, 56, *LATEST_FIELDS)
    raw_quote = dict.fromkeys(fields)
    raw_quote.update({5: "USHJ562720", 55: "N电网设备ETF天弘", 6: 1, 13: 0})
    quote = latest(packet([raw_quote], fields, request_id=200), "USHJ", [CODE], 10000)
    prices.authenticated = AsyncMock(side_effect=[ROWS, EmptyHistoryResponse(1, 210), quote])
    responses, files = [], []

    async def request(method, url, **kwargs):
        if isinstance(kwargs["policy"], FilePolicy):
            path = tmp_path / "listing.pdf"
            body = pdf_bytes(TEXT)
            path.write_bytes(body)
            files.append(path)
            response = SimpleNamespace(
                artifact=dict(
                    path=str(path), bytes=len(body), sha256=hashlib.sha256(body).hexdigest()
                ),
                extensions={},
                close=Mock(),
            )
        else:
            response = SimpleNamespace(content=page([NOTICE]), close=Mock())
        responses.append(response)
        return response

    monkeypatch.setattr(prices.http, "request", request)
    original = prices.confirmation.page_status

    async def status(*args):
        await manager.registry.get("archive.worker").flush()
        return await original(*args)

    monkeypatch.setattr(prices.confirmation, "page_status", status)
    with pytest.raises(CollectionSourceGap):
        await prices.execute(fresh=True)
    cursor = (await prices.ingest.checkpoint(prices.job_key))["cursor"]
    assert cursor["phase"] == "complete" and cursor["pages"] == 1
    assert cursor["source_gap_examples"] == [CODE]
    assert prices.stats["prelisting_example"]["listing_date"] == "2026-11-19"
    assert not (await prices.query.browse(code=CODE))["rows"]
    assert (await prices.query.browse(code="511980.SH"))["rows"]
    with prices.query.mysql.read_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM yuanhang_etf_price_year WHERE unified_code=:c"),
                dict(c=CODE),
            ).scalar_one()
            == 0
        )
    assert await store.client.xlen(store.stream) == 0
    assert all(r.close.call_count == 1 for r in responses)
    assert files and all(not p.exists() for p in files)
    assert prices.http.buffer_budget.used == 0
