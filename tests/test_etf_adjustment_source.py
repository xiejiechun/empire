import copy
import json

import pytest

from empire.features.etf_fundamentals import adjustment_source as source
from empire.features.etf_fundamentals.adjustment_contract import validate
from empire.sources import fund_announcements as notices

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
        notices.parse(index_raw([NOTICE, NOTICE]), CODE, 1, 0)
    with pytest.raises(ValueError):
        notices.parse(index_raw([NOTICE], total=101), CODE, 1, 0)
    assert notices.parse(index_raw([]), CODE, 1, 0) == (0, [])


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


def test_accounting_currency_word_order_without_repairing_broken_pdf_text():
    body = VALUATION.replace("货币单位为人民币元", "基金核算以人民币为记账本位币，以人民币元为记账单位")
    assert source.valuation(body, CODE, NOTICE)["currency"] == "CNY"
    assert source.valuation(body.replace("以人民币为记账本位币", "以美元为记账本位币"), CODE, NOTICE) is None
    assert source.valuation(body + "另有美元份额", CODE, NOTICE) is None


def test_implementation_punctuation_and_explicit_record_day_variants():
    body = BODY.replace("份额拆分日（2022年8月26日）日终进行了基金份额拆分", "份额拆分日（权益登记日当日，即2022年8月26日）")
    body = body.replace("前的基金份额", "前，基金份额").replace("后的基金份额", "后，基金份额")
    item = source.implemented(body, CODE, NOTICE, DISCOVERED)
    assert item["status"] == "implemented" and item["pre_shares"] == "5173467244"
    assert source.known_implementation(item)
    assert not source.known_implementation(source.implemented(body.replace("8月26日", "8月25日"), CODE, NOTICE, DISCOVERED))


def test_szse_actual_result_preserves_unknown_daily_alignment():
    item = source.implemented(BODY.replace("510500", "159246"), "159246.SZ", NOTICE, DISCOVERED)
    assert source.known_implementation(item)
    assert item["status"] == "unconfirmed" and item["snapshot_basis"] == "unknown"
    from empire.features.etf_fundamentals.adjustment_math import adjusted_flow
    with pytest.raises(ValueError, match="快照边界"):
        adjusted_flow("5173467244", "5925768617", "1", [item])
    assert not source.known_implementation({**item, "rounding_rule": "unknown"})
    assert not source.known_implementation({**item, "post_shares": "5173467244"})


def test_securities_fx_notice_is_not_a_share_event_but_mixed_title_is():
    title = "大成基金关于旗下ETF调整代理买卖替代证券折算汇率并修订招募说明书的公告"
    assert not source.event_notice(title)
    assert source.event_notice(title + "及基金份额折算")
    assert source.event_notice("关于基金份额合并、强制赎回的公告")


def test_ratio_before_label_preserves_direction_and_rejects_conflicting_ratios():
    body = BODY.replace("拆分比例为1.14539", "将按1：1.14539的拆分比例进行拆分")
    assert source.implemented(body, CODE, NOTICE, DISCOVERED)["ratio_new"] == "1.14539"
    assert source.implemented(body + "拆分比例为2", CODE, NOTICE, DISCOVERED)["ratio_new"] is None
    assert source.implemented(body.replace("1：1.14539", "1.14539：1"), CODE, NOTICE, DISCOVERED)["ratio_new"] is None


def test_nav_definition_with_explicit_division_result_still_requires_currency():
    body = VALUATION.replace("计算日基金份额总数", "估值日基金份额所得数值")
    assert source.valuation(body, CODE, NOTICE)["nav_basis_shares"] == "1"
    assert source.valuation(body.replace("货币单位为人民币元", "币种未知"), CODE, NOTICE) is None
    assert source.valuation(body + "另有美元份额", CODE, NOTICE) is None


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


def test_notice_file_identity_and_contract_precision_rejected():
    assert notices.notice_url(CODE, NOTICE["notice_id"]) == "http://pdf.dfcfw.com/pdf/H2_AN202208291577764682_1.pdf"
    with pytest.raises(ValueError, match="ID无效"):
        notices.notice_url(CODE, "../unverified")
    p = copy.deepcopy(payload())
    p["basis"][0]["nav_basis_shares"] = "1.0000000000000000001"
    with pytest.raises(ValueError):
        validate(p)


@pytest.mark.parametrize("title", [
    "关于中证500交易型开放式指数证券投资基金实施基金份额折算及相关业务安排的第五次提示性公告",
    "中证500交易型开放式指数证券投资基金因份额折算暂停申购赎回业务的公告",
    "关于中证500交易型开放式指数证券投资基金实施基金份额折算及相关业务安排的公告",
])
def test_real_2015_plan_and_result_keep_same_fund_and_actual_date(title):
    result = dict(title="关于中证500交易型开放式指数证券投资基金份额折算结果及恢复交易和申购赎回公告", effective_date="2015-04-14")
    body = "份额折算日（除权日）：2015年4月14日。"
    assert source.same_conversion(body, dict(title=title), result)
    assert not source.same_conversion(body.replace("4月14", "4月15"), dict(title=title), result)
    assert not source.same_conversion(body, dict(title=title.replace("中证500", "中证1000")), result)


def test_real_suspension_notice_must_explicitly_link_conversion_and_date():
    notice = dict(title="中证500交易型开放式指数证券投资基金因份额折算暂停申购赎回业务的公告")
    result = dict(title="关于中证500交易型开放式指数证券投资基金份额折算结果及恢复交易和申购赎回公告", effective_date="2015-04-14")
    body = "本基金将于2015年4月13日和2015年4月14日暂停办理申购、赎回业务，并于2015年4月15日起恢复。"
    assert source.same_conversion(body, notice, result)
    assert not source.same_conversion(body.replace("4月14日", "4月12日"), notice, result)
    assert not source.same_conversion(body, dict(title=notice['title'].replace("因份额折算", "")), result)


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
