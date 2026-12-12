from datetime import date, timedelta

import pytest

from empire.features.pbc_buyout.source import BASE, identity, parse_notice


def notice(title, operation, months, days, dated=""):
    signed = "2026年11月13日" if "[2026]" in title else "2025年6月6日"
    html = f"<h2>{title}</h2><p>{operation}，中国人民银行将以固定数量、利率招标、多重价位中标方式开展2000亿元买断式逆回购操作，期限为{months}个月（{days}天）{dated}。</p><p>中国人民银行公开市场业务操作室</p><p>{signed}</p>"
    return parse_notice(html.encode(), title, BASE + "123/index.html")[0]


def test_only_buyout_tenders():
    assert identity("公开市场逆回购招标公告 [2026]第23号") is None
    assert identity("公开市场买断式逆回购业务公告 [2025]第5号") is None
    assert identity("公开市场买断式逆回购招标公告 [2026]第22号") == "2026-22"


def test_explicit_and_derived_dates():
    title = "公开市场买断式逆回购招标公告 [2026]第22号"
    row = notice(title, "2026年11月16日", 6, 180, "，到期日为2027年5月15日（遇节假日顺延）")
    assert row["nominal_due_on"] == row["announced_due_on"] == "2027-05-15"
    row = notice("公开市场买断式逆回购招标公告 [2025]第1号", "2025年6月6日", 3, 91)
    assert row["announced_due_on"] is None
    assert row["nominal_due_on"] == "2025-09-05"
    assert date.fromisoformat(row["nominal_due_on"]) == date(2025, 6, 6) + timedelta(days=91)
    with pytest.raises(ValueError, match="不符"):
        notice(title, "2026年11月16日", 6, 180, "，到期日为2027年5月14日")


def test_split_tenors_reconcile_total_and_have_independent_maturities():
    title = "公开市场买断式逆回购招标公告 [2025]第3号"
    body = (
        f"<h2>{title}</h2><p>2025年7月15日，中国人民银行将开展14000亿元买断式逆回购操作。</p>"
        "<table><tr><td><p>3个月（91天）</p></td><td><p>8000亿元</p></td></tr>"
        "<tr><td><p>6个月（182天）</p></td><td><p>6000亿元</p></td></tr></table>"
        "<p>中国人民银行公开市场业务操作室2025年7月14日</p>"
    )

    def parse(raw):
        return parse_notice(raw.encode(), title, BASE + "5779110/index.html")

    assert [(r["amount_yi"], r["nominal_due_on"]) for r in parse(body)] == [
        ("8000", "2025-10-14"),
        ("6000", "2026-01-13"),
    ]
    with pytest.raises(ValueError, match="总量"):
        parse(body.replace("14000亿元", "13000亿元"))
