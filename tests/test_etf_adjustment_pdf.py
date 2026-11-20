import asyncio
import hashlib
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from empire.features.etf_fundamentals.adjustment_download import AdjustmentDownloads
from empire.plugins.infra.resources import ByteBudget
from empire.sources.pdf_text import (
    MAX_FILE,
    MAX_TEXT,
    PdfParser,
    encoded_result,
    extract,
)
from tests.etf_pdf_fixture import pdf_bytes


def save(tmp_path, content):
    path = tmp_path / "notice.pdf"
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()


def test_pdf_unicode_all_pages_and_digest_validation(tmp_path):
    text = "基金代码510500。基金份额拆分比例1.14539；人民币元。"
    path, digest = save(tmp_path, pdf_bytes(text, pages=2))
    result = extract(path, digest)
    assert result["pages"] == 2 and result["text"].count(text) == 2
    with pytest.raises(ValueError, match="摘要变化"):
        extract(path, "0" * 64)


@pytest.mark.asyncio
async def test_large_contract_with_small_text_fits_bounded_worker(tmp_path):
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject

    writer = PdfWriter(clone_from=BytesIO(pdf_bytes("人民币合同完整正文")))
    embedded = DecodedStreamObject()
    embedded.set_data(b"x" * (9 * 1024**2))
    writer._add_object(embedded)
    content = BytesIO()
    writer.write(content)
    path, digest = save(tmp_path, content.getvalue())
    assert 8 * 1024**2 < path.stat().st_size < MAX_FILE == 32 * 1024**2
    result = await PdfParser().parse(path, digest)
    assert result["text"] == "人民币合同完整正文" and result["pages"] == 1
    with path.open("wb") as stream:
        stream.truncate(MAX_FILE + 1)
    with pytest.raises(ValueError, match="文件大小超限"):
        extract(path, digest)


def test_source_xref_crlf_padding_is_corrected_then_strictly_parsed(tmp_path):
    raw = pdf_bytes("人民币每份净值1.14539")
    footer = re.search(rb"startxref\s+([0-9]+)\s+%%EOF", raw)
    offset = int(footer[1])
    padded = raw[:offset] + b"\r\n" + raw[offset:]
    path, digest = save(tmp_path, padded)
    result = extract(path, digest)
    assert result["xref_padding_corrected"] and result["text"] == "人民币每份净值1.14539"
    assert path.read_bytes() == padded  # Source evidence is never rewritten.
    for invalid in (b"wrong", b" " * 17):
        path, digest = save(tmp_path, raw[:offset] + invalid + raw[offset:])
        with pytest.raises(Exception):
            extract(path, digest)
    path, digest = save(tmp_path, padded.replace(b"/Root", b"/Lost"))
    with pytest.raises(Exception):
        extract(path, digest)


def test_complete_page_tree_does_not_truncate_at_stale_ancestor_count(tmp_path):
    raw = pdf_bytes("人民币最后一页也必须读取", pages=2)
    assert b"/Count 2" in raw
    path, digest = save(tmp_path, raw.replace(b"/Count 2", b"/Count 1"))
    result = extract(path, digest)
    assert result["pages"] == 2 and result["page_count_mismatch"] == 1
    assert result["text"].count("人民币最后一页也必须读取") == 2


@pytest.mark.parametrize("defect", ["duplicate", "cycle", "missing"])
def test_incomplete_duplicate_or_cyclic_page_tree_still_fails(tmp_path, defect):
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import IndirectObject

    writer = PdfWriter(clone_from=BytesIO(pdf_bytes("完整基金依据")))
    pages = writer._root_object["/Pages"]
    children = pages["/Kids"]
    children.append(children[0] if defect == "duplicate" else
                    pages.indirect_reference if defect == "cycle" else IndirectObject(99999, 0, writer))
    output = BytesIO()
    writer.write(output)
    path, digest = save(tmp_path, output.getvalue())
    with pytest.raises(ValueError, match="页树"):
        extract(path, digest)


def test_worker_rejects_json_escape_expansion_before_pipe_output():
    import json

    result = encoded_result(dict(text="\x00" * MAX_TEXT, pages=1))
    assert len(result) < 256 and "error" in json.loads(result)
    assert json.loads(encoded_result(dict(text="人民币", pages=1)))["text"] == "人民币"


@pytest.mark.parametrize("content", [b"%PDF-broken", pdf_bytes(""), pdf_bytes("secret", encrypted=True), pdf_bytes("x", pages=257)], ids=["corrupt", "empty", "encrypted", "too-many-pages"])
def test_pdf_rejects_corrupt_encrypted_empty_or_excess_pages(tmp_path, content):
    path, digest = save(tmp_path, content)
    with pytest.raises(Exception):
        extract(path, digest)


@pytest.mark.asyncio
async def test_real_resource_limited_pdf_worker(tmp_path):
    text = "基金净值货币单位为人民币元，基金份额510500。"
    path, digest = save(tmp_path, pdf_bytes(text))
    parser = PdfParser()
    result = await parser.parse(path, digest)
    assert result["pages"] == 1 and text in result["text"]
    assert path.exists()  # The download owner controls the PDF lifetime.


@pytest.mark.asyncio
async def test_pdf_utf16_pairs_and_unmapped_units_are_not_dropped(tmp_path):
    path, digest = save(tmp_path, pdf_bytes("人民币\ud83d\ude00\ud800份额1.14539"))
    result = await PdfParser().parse(path, digest)
    assert result["text"] == "人民币😀�份额1.14539"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, ValueError("invalid PDF"), asyncio.CancelledError()], ids=["success", "invalid", "cancel"])
async def test_pdf_download_cleanup_budget_and_no_parse_retry(tmp_path, failure):
    path, digest = save(tmp_path, pdf_bytes("source text"))
    response = SimpleNamespace(
        artifact=dict(path=str(path), sha256=digest, bytes=path.stat().st_size),
        extensions={}, close=Mock(),
    )
    reader = AdjustmentDownloads()
    reader.records = SimpleNamespace(add_error=AsyncMock())
    reader.ingest = SimpleNamespace(ensure_capacity=AsyncMock())
    reader.stats = dict(requests=0, response_bytes=0, wire_bytes=0)
    reader.http = SimpleNamespace(buffer_budget=ByteBudget(16 * 1024**2), request=AsyncMock(return_value=response))
    reader.domains, reader.project_id, reader.referer, reader.request_retries = ("dfcfw.com",), "test", "https://fundf10.eastmoney.com/", 0
    reader.pdf_parser = SimpleNamespace(parse=AsyncMock(return_value=dict(text="source text"), side_effect=failure))
    notice = dict(notice_id="AN202208291577764682", announced_date="2022-08-29")
    if failure is None:
        assert await reader.body("510500.SH", notice, None) == "source text"
    else:
        with pytest.raises(type(failure)):
            await reader.body("510500.SH", notice, None)
    assert not path.exists() and reader.http.buffer_budget.used == 0
    response.close.assert_called_once()
    reader.http.request.assert_awaited_once()
    assert notice["announced_date"] == "2022-08-29"


@pytest.mark.asyncio
async def test_pdf_uses_exact_workspace_from_already_grown_unit_lease(tmp_path):
    from empire.contracts.download import FilePolicy
    from empire.plugins.collection.unit_prefetch import BorrowedReservation

    path, digest = save(tmp_path, pdf_bytes("source text"))
    budget = ByteBudget(32 * 1024**2)
    owner = budget.try_reserve(24 * 1024**2)
    unit = BorrowedReservation(owner, 256 * 1024)
    assert unit.grow_to(1024 * 1024)  # Earlier JSON read has grown this view.
    response = SimpleNamespace(artifact=dict(path=str(path), sha256=digest, bytes=path.stat().st_size), extensions={}, close=Mock())

    async def request(*args, **kwargs):
        policy, view = kwargs["policy"], kwargs["reservation"]
        assert isinstance(policy, FilePolicy)
        assert policy.max_body_bytes == policy.max_wire_bytes == MAX_FILE
        assert view.size == policy.reservation_bytes == 256 * 1024
        assert view.budget is budget and not view.released
        view.release()
        assert not owner.released
        return response

    reader = AdjustmentDownloads()
    reader.records = SimpleNamespace(add_error=AsyncMock())
    reader.ingest = SimpleNamespace(ensure_capacity=AsyncMock())
    reader.stats = dict(requests=0, response_bytes=0, wire_bytes=0)
    reader.http = SimpleNamespace(buffer_budget=budget, request=AsyncMock(side_effect=request))
    reader.domains, reader.project_id, reader.referer, reader.request_retries = ("dfcfw.com",), "test", "https://fundf10.eastmoney.com/", 0
    reader.pdf_parser = SimpleNamespace(parse=AsyncMock(return_value=dict(text="source text")))
    try:
        assert await reader.body("510500.SH", dict(notice_id="AN202208291577764682"), unit) == "source text"
        assert not path.exists() and not owner.released
    finally:
        owner.release()
    assert budget.used == 0


@pytest.mark.asyncio
async def test_pdf_parse_failure_records_security_notice_and_hash(tmp_path):
    from empire.sources import pdf_text as module

    path, digest = save(tmp_path, pdf_bytes("source text"))
    response = SimpleNamespace(artifact=dict(path=str(path), sha256=digest, bytes=path.stat().st_size),
        extensions={}, close=Mock())
    reader = AdjustmentDownloads()
    reader.ingest = SimpleNamespace(ensure_capacity=AsyncMock())
    reader.stats = dict(requests=0, response_bytes=0, wire_bytes=0)
    reader.records = SimpleNamespace(add_error=AsyncMock())
    reader.http = SimpleNamespace(buffer_budget=ByteBudget(16 * 1024**2), request=AsyncMock(return_value=response))
    reader.domains, reader.project_id, reader.referer, reader.request_retries = ("dfcfw.com",), "test", "https://fundf10.eastmoney.com/", 0
    parse_failure = ValueError("PDF解析超过60秒墙钟时限")
    parse_failure.pdf_diagnostics = dict(phase='startup', wall_seconds=60)
    reader.pdf_parser = SimpleNamespace(parse=AsyncMock(side_effect=parse_failure))
    with pytest.raises(ValueError, match="515880.SH 公告AN202601271818471922") as failure:
        await reader.body("515880.SH", dict(notice_id="AN202601271818471922"), None)
    assert failure.value.diagnostic_recorded
    fields = reader.records.add_error.call_args.kwargs
    assert fields["stage"] == "pdf_parse"
    assert fields["metadata"]["code"] == "515880.SH" and fields["metadata"]["file_sha256"] == digest
    assert fields['metadata']['parser'] == dict(phase='startup', wall_seconds=60)
    assert "raw_body" not in fields
    assert not path.exists() and reader.http.buffer_budget.used == 0
    reader.http.request.assert_awaited_once()
    assert module.CPU_SECONDS == 10 and module.WALL_SECONDS == 60
