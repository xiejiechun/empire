"""ETF history absence needs explicit listing date, never a quote/name guess."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from empire.features.yuanhang_etf.availability import ListingProof, listing_date
from empire.features.yuanhang_etf.price_collector import PriceCollector
from empire.sources.yuanhang_wire import EmptyHistoryResponse
from tests.test_yuanhang_etf import configured

CODE = "562720.SH"
TEXT = "上市交易的证券交易所：上海证券交易所。上市交易日期：2026年11月19日。场内简称：电网TH。扩位简称：电网设备ETF天弘。基金代码：562720。"
NOTICE = dict(
    ID="AN202611151831732176",
    PUBLISHDATEDesc="2026-11-16",
    FUNDCODE="562720",
    TITLE="天弘中证电网设备主题ETF上市交易公告书",
)


def page(rows, total=None, page=1):
    return json.dumps(
        dict(
            TotalCount=len(rows) if total is None else total,
            Data=rows,
            ErrCode=0,
            PageIndex=page,
            PageSize=100,
            Expansion=0,
        )
    ).encode()


@pytest.mark.parametrize(
    "text,market",
    [
        (
            "基金代码：000001。上市交易日期：2026年11月19日。上市交易的证券交易所：上海证券交易所",
            "USHJ",
        ),
        (TEXT + "上市交易日期：2026年11月20日", "USHJ"),
        (TEXT, "USZJ"),
        (TEXT.replace("上市交易日期", "基金成立日期"), "USHJ"),
        (TEXT.replace("11月19日", "02月30日"), "USHJ"),
        (TEXT.replace("2026年", "2099年"), "USHJ"),
    ],
    ids=[
        "wrong-code",
        "conflicting-dates",
        "wrong-exchange",
        "inception-not-listing",
        "invalid-date",
        "date-outside-supported-range",
    ],
)
def test_invalid_listing_proof_does_not_create_prelisting(text, market):
    with pytest.raises(ValueError):
        listing_date(text, CODE, market)


def test_code_boundary_survives_pdf_linebreak_before_next_numbered_item():
    body = TEXT.replace('基金代码：562720。', '基 金代 码 ： 562720\n4、其他基金资料')
    assert listing_date(body, CODE, 'USHJ') == '2026-11-19'
    with pytest.raises(ValueError):
        listing_date(body.replace('562720\n4、', '5627204、'), CODE, 'USHJ')


@pytest.mark.parametrize("name", ["电网TH", "N电网设备ETF天弘"])
async def test_reference_price_and_source_alias_with_exact_listing_proof_defer(monkeypatch, name):
    c = configured()
    c.plans = {CODE: dict(start="2026-01-01", through="2026-11-18")}
    c.catalog_names = {CODE: "电网设备ETF天弘"}
    quote = dict(
        code=CODE,
        native_market="USHJ",
        name=name,
        previous_close="0.992",
        volume="0",
        open=None,
        high=None,
        low=None,
        latest=None,
        amount=None,
    )
    c.authenticated = AsyncMock(side_effect=[EmptyHistoryResponse(1, 210), [quote]])
    reminder = dict(NOTICE, ID='AN202611171831732177', PUBLISHDATEDesc='2026-11-18',
        TITLE='天弘中证电网设备主题ETF上市交易提示性公告')
    response = SimpleNamespace(content=page([reminder, NOTICE]), close=Mock())
    c.http.request = AsyncMock(return_value=response)
    c.http.response_policy = lambda _: None
    body = AsyncMock(return_value=TEXT)
    monkeypatch.setattr(ListingProof, "body", body)
    result, observed = await PriceCollector.fetch(c, [CODE, "USHJ"], reservation=None)
    assert result is None and observed.tzinfo is not None
    assert c.stats["prelisting_example"]["listing_date"] == "2026-11-19"
    assert not c.ingest.events
    assert c.authenticated.await_count == 2 and c.http.request.await_count == body.await_count == 1
    assert body.call_args.args[1]['notice_id'] == NOTICE['ID']
    response.close.assert_called_once()


@pytest.mark.parametrize(
    "kind", ["already-listed", "no-notice", "wrong-code", "future-publication"]
)
async def test_unknown_or_contradictory_listing_still_errors(monkeypatch, kind):
    c = configured()
    c.http.response_policy = lambda _: None
    notice = dict(NOTICE)
    if kind == "future-publication":
        notice["PUBLISHDATEDesc"] = "2026-11-19"
    if kind == "wrong-code":
        notice["FUNDCODE"] = "000001"
    response = SimpleNamespace(content=page([] if kind == "no-notice" else [notice]), close=Mock())
    c.http.request = AsyncMock(return_value=response)
    monkeypatch.setattr(
        ListingProof,
        "body",
        AsyncMock(
            return_value=TEXT.replace("11月19日", "11月17日") if kind == "already-listed" else TEXT
        ),
    )
    with pytest.raises(ValueError):
        await ListingProof(c).prelisting(CODE, "USHJ", "2026-11-18", None)
    response.close.assert_called_once()
    assert not c.ingest.events


async def test_listing_lookup_is_bounded_to_three_complete_pages(monkeypatch):
    c = configured()
    c.http.response_policy = lambda _: None
    responses = []

    async def request(*args, **kwargs):
        n = kwargs["params"]["pageIndex"]
        rows = [
            dict(NOTICE, ID=f"AN20261116{i:010d}", TITLE="日常申赎公告")
            for i in range((n - 1) * 100, n * 100)
        ]
        response = SimpleNamespace(content=page(rows, total=500, page=n), close=Mock())
        responses.append(response)
        return response

    c.http.request = AsyncMock(side_effect=request)
    body = AsyncMock()
    monkeypatch.setattr(ListingProof, "body", body)
    with pytest.raises(ValueError, match="可靠上市公告"):
        await ListingProof(c).prelisting(CODE, "USHJ", "2026-11-18", None)
    assert c.http.request.await_count == 3
    body.assert_not_called()
    assert all(r.close.called for r in responses)
