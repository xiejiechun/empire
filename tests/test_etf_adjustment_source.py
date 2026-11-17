import copy
import json

import pytest

from empire.features.etf_fundamentals import adjustment_source as source
from empire.features.etf_fundamentals.adjustment_contract import validate

CODE = "510500.SH"
NOTICE = dict(
    notice_id="AN202208291577764682",
    announced_date="2022-08-29",
    title="关于中证500交易型开放式指数证券投资基金基金份额拆分结果的公告",
)
DISCOVERED = dict(
    event_key="split:2022-08-26",
    effective_date="2022-08-26",
    event_type="split",
    discovery_ratio="1:1.1454",
)
BODY = """基金代码：510500。份额拆分日（2022年8月26日）日终进行了基金份额拆分。
本基金本次基金份额拆分比例为1.14539。小数点后基金份额按照上进位原则取整。
本基金拆分前的基金份额总额为5,173,467,244.00份；
本基金拆分后的基金份额总额为5,925,768,617.00份。"""
VALUATION = "本基金公开披露的信息除特别说明外，货币单位为人民币元。基金份额净值：指计算日基金资产净值除以计算日基金份额总数。"


def discovery_html(split=None, cash=None, code=CODE):
    def table(headers, cells):
        return (
            "<table><tr>"
            + "".join(f"<th>{h}</th>" for h in headers)
            + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in cells)
            + "</table>"
        )

    return (
        f"<html><title>ETF({code[:6]})分红送配</title>"
        + table(
            ["年份", "拆分折算日", "拆分类型", "拆分折算比例"],
            split if split is not None else [["暂无拆分信息!"]],
        )
        + table(
            ["年份", "权益登记日", "除息日", "每10份分红", "分红发放日"],
            cash if cash is not None else [["暂无分红信息!"]],
        )
        + "</html>"
    ).encode()


def index_raw(rows, page=1, category=0, total=None):
    return json.dumps(
        dict(
            ErrCode=0,
            TotalCount=len(rows) if total is None else total,
            PageIndex=page,
            PageSize=100,
            Expansion=category,
            Data=[
                dict(
                    ID=r["notice_id"],
                    PUBLISHDATEDesc=r["announced_date"],
                    TITLE=r["title"],
                    FUNDCODE=CODE[:6],
                )
                for r in rows
            ],
        )
    ).encode()


def content_raw(body=BODY, pages=1, identity=NOTICE["notice_id"], code=CODE):
    return json.dumps(
        dict(
            success=1,
            data=dict(
                art_code=identity,
                security=[dict(stock=code[:6])],
                page_size=pages,
                notice_content=body,
                notice_title=NOTICE["title"],
                notice_date=NOTICE["announced_date"],
            ),
        )
    ).encode()


def payload(events=None):
    from empire.features.etf_fundamentals.contract import digest

    return dict(
        page=1,
        code=CODE,
        start="2022-01-01",
        through="2022-12-31",
        basis=[source.valuation(VALUATION, CODE, {**NOTICE, "announced_date": "2021-03-30"})],
        events=events
        if events is not None
        else [source.implemented(BODY, CODE, NOTICE, DISCOVERED)],
        index_hash=digest([NOTICE]),
        index_count=1,
        unresolved_count=0,
    )


def test_real_precision_and_aggregate_rounding_are_preserved():
    item = source.implemented(BODY, CODE, NOTICE, DISCOVERED)
    assert (
        item["status"],
        item["ratio_new"],
        item["pre_shares"],
        item["post_shares"],
        item["rounding_rule"],
    ) == ("implemented", "1.14539", "5173467244", "5925768617", "ceiling")
    assert validate(payload())


def test_discovery_has_explicit_empty_identity_and_cash_semantics():
    assert source.discovery(discovery_html(), CODE) == []
    found = source.discovery(
        discovery_html(
            [["2022年", "2022-08-26", "份额折算", "1:1.1454"]],
            [["2022年", "2022-01-05", "2022-01-06", "每10份派现金0.1000元", "2022-01-10"]],
        ),
        CODE,
    )
    assert [r["event_type"] for r in found] == ["cash_dividend", "split"]
    with pytest.raises(ValueError):
        source.discovery(discovery_html(code="510300.SH"), CODE)
    with pytest.raises(ValueError):
        source.discovery(discovery_html(split=[]), CODE)


@pytest.mark.parametrize("replacement", ["每10份派份额0.1000份", "暂无分红信息", "现金或红利再投"])
def test_unknown_cash_format_is_not_implicitly_cash(replacement):
    with pytest.raises(ValueError):
        source.discovery(
            discovery_html(
                cash=[["2022年", "2022-01-05", "2022-01-06", replacement, "2022-01-10"]]
            ),
            CODE,
        )


def test_duplicate_discovery_and_index_missing_same_count_rejected():
    r = ["2022年", "2022-08-26", "份额折算", "1:1.1454"]
    with pytest.raises(ValueError):
        source.discovery(discovery_html([r, r]), CODE)
    with pytest.raises(ValueError):
        source.announcements(index_raw([NOTICE, NOTICE]), CODE, 1, 0)
    with pytest.raises(ValueError):
        source.announcements(index_raw([NOTICE], total=101), CODE, 1, 0)
    assert source.announcements(index_raw([]), CODE, 1, 0) == (0, [])


@pytest.mark.parametrize(
    "body",
    [
        BODY.replace("2022年8月26日", "2022年8月25日"),
        BODY.replace("1.14539", "2.14539"),
        BODY.replace("上进位", "未知舍入"),
        BODY.replace("510500", "510300"),
    ],
)
def test_unverified_implementation_never_becomes_ratio_one(body):
    assert source.implemented(body, CODE, NOTICE, DISCOVERED)["status"] == "unconfirmed"


def test_currency_requires_own_contract_and_per_share_definition():
    assert source.valuation(VALUATION, CODE, NOTICE)["currency"] == "CNY"
    for text in (
        "交易币种人民币，基金份额净值为1元",
        "货币单位为人民币元",
        VALUATION + "另有美元份额",
    ):
        assert source.valuation(text, CODE, NOTICE) is None


def test_nearby_unrelated_event_cannot_be_swallowed():
    result = {**NOTICE, "effective_date": "2022-08-26"}
    assert source.same_conversion(
        BODY, {**NOTICE, "title": NOTICE["title"].replace("结果", "实施")}, result
    )
    assert not source.same_conversion(
        BODY, {**NOTICE, "title": NOTICE["title"].replace("中证500", "中证1000")}, result
    )
    assert not source.same_conversion(
        BODY.replace("2022年8月26日", "2022年8月27日"), NOTICE, result
    )


def test_content_identity_pagination_and_contract_precision_rejected():
    assert source.content_page(content_raw(), CODE, NOTICE["notice_id"])[0] == 1
    for raw in (content_raw(pages=0), content_raw(code="510300.SH"), content_raw(body="")):
        with pytest.raises(ValueError):
            source.content_page(raw, CODE, NOTICE["notice_id"])
    p = copy.deepcopy(payload())
    p["basis"][0]["nav_basis_shares"] = "1.0000000000000000001"
    with pytest.raises(ValueError):
        validate(p)


@pytest.mark.asyncio
async def test_only_empty_content_retries_once_and_never_skips_a_page():
    from unittest.mock import AsyncMock

    from empire.features.etf_fundamentals.adjustment_download import AdjustmentDownloads

    d = AdjustmentDownloads()
    valid = (1, NOTICE["title"], NOTICE["announced_date"], BODY)
    d.read = AsyncMock(side_effect=[source.EmptyContent("empty"), valid])
    assert await d.body(CODE, NOTICE, None) == BODY
    assert d.read.await_count == 2
    d.read = AsyncMock(side_effect=source.EmptyContent("empty"))
    with pytest.raises(source.EmptyContent):
        await d.body(CODE, NOTICE, None)
    assert d.read.await_count == 2
    d.read = AsyncMock(side_effect=ValueError("wrong identity"))
    with pytest.raises(ValueError, match="wrong identity"):
        await d.body(CODE, NOTICE, None)
    assert d.read.await_count == 1


@pytest.mark.asyncio
async def test_same_article_uses_later_one_day_publication_boundary():
    from unittest.mock import AsyncMock

    from empire.features.etf_fundamentals.adjustment_download import AdjustmentDownloads

    d = AdjustmentDownloads()
    n = dict(NOTICE)
    d.read = AsyncMock(return_value=(1, NOTICE["title"], "2022-08-30", BODY))
    assert await d.body(CODE, n, None) == BODY
    assert n["announced_date"] == "2022-08-30"
    d.read = AsyncMock(return_value=(1, NOTICE["title"], "2022-09-01", BODY))
    with pytest.raises(ValueError, match="不一致"):
        await d.body(CODE, dict(NOTICE), None)


def test_preparation_rejects_a_gap_between_applicable_contracts():
    from datetime import date
    from decimal import Decimal

    from empire.features.etf_fundamentals.adjustment_preparation import continuous_basis

    def rule(first, last):
        return dict(
            valid_from=date.fromisoformat(first),
            valid_to=date.fromisoformat(last) if last else None,
            currency="CNY",
            nav_basis_shares=Decimal(1),
        )

    context = dict(rules={CODE: [rule("2021-01-01", "2022-03-01"), rule("2022-04-01", None)]})
    assert not continuous_basis(context, CODE, date(2022, 1, 1), date(2022, 12, 31))
    assert continuous_basis(context, CODE, date(2022, 4, 1), date(2022, 12, 31))
    context["rules"][CODE][0]["valid_to"] = date(2022, 3, 31)
    assert continuous_basis(context, CODE, date(2022, 1, 1), date(2022, 12, 31))
