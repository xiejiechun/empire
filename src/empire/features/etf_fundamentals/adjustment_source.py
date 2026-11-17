"""Strict discovery and source-backed parameters; price jumps never create events."""

import hashlib
import re
from decimal import Decimal, localcontext

from empire.features.etf_fundamentals.adjustment_math import (
    converted_baseline,
    decimal_text,
    precise,
)
from empire.features.etf_fundamentals.contract import day
from empire.features.etf_fundamentals.source import document, integer
from empire.sources.html import Document

ANNOUNCEMENTS = "https://api.fund.eastmoney.com/f10/JJGG"
EVENT_WORDS = re.compile(r"拆分|分拆|折算|缩份|份额合并|红利再投资|份额转换|强制赎回")
ARTICLE = re.compile(r"AN[0-9]{18}")


def event_notice(title):
    """Keep unknown share changes; a securities FX conversion is not one."""
    if "代理买卖替代证券折算汇率" in title:
        title = title.replace("代理买卖替代证券折算汇率", "")
    return bool(EVENT_WORDS.search(title))


def notice_url(code, identity):
    if identity is None:
        return f"https://fundf10.eastmoney.com/fhsp_{code[:6]}.html"
    if not ARTICLE.fullmatch(identity):
        raise ValueError("ETF公告ID无效")
    return f"http://pdf.dfcfw.com/pdf/H2_{identity}_1.pdf"


def discovery(raw, code):
    root = Document(raw.decode("utf-8")).root
    titles = root.find("title")
    if len(titles) != 1 or f"({code[:6]})" not in titles[0].text():
        raise ValueError("ETF分红拆分页面证券身份错误")
    tables = root.find("table")
    split = [
        t
        for t in tables
        if [x.text() for x in t.find("th")] == ["年份", "拆分折算日", "拆分类型", "拆分折算比例"]
    ]
    cash = [
        t
        for t in tables
        if [x.text() for x in t.find("th")]
        == ["年份", "权益登记日", "除息日", "每10份分红", "分红发放日"]
    ]
    if len(split) != 1 or len(cash) != 1:
        raise ValueError("ETF完整分红拆分表缺失或结构改变")
    result = []
    for table, kind, count, empty in (
        (split[0], "split", 4, "暂无拆分信息!"),
        (cash[0], "cash_dividend", 5, "暂无分红信息!"),
    ):
        rows = [[c.text() for c in tr.find("td")] for tr in table.find("tr")]
        rows = [r for r in rows if r]
        if rows == [[empty]]:
            continue
        if not rows or len(rows) > 1000:
            raise ValueError("ETF事件表没有合法空集或超过上限")
        seen = set()
        for r in rows:
            if len(r) != count or r[0] != r[1][:4] + "年":
                raise ValueError("ETF事件表字段或年度异常")
            stamp = day(r[1] if kind == "split" else r[2])
            key = kind + ":" + stamp
            if key in seen:
                raise ValueError("ETF事件同日多条，不能自动选取")
            seen.add(key)
            if kind == "split" and not re.fullmatch(r"[0-9.]+:[0-9.]+", r[3]):
                raise ValueError("ETF事件发现比例无效")
            if kind == "cash_dividend" and not re.fullmatch(r"每10份派现金[0-9.]+元", r[3]):
                raise ValueError("ETF分红含未确认的非现金方式")
            result.append(
                dict(
                    event_key=key,
                    effective_date=stamp,
                    event_type=kind,
                    discovery_ratio=r[3] if kind == "split" else None,
                )
            )
    return sorted(result, key=lambda x: (x["effective_date"], x["event_key"]))


def announcements(raw, code, page, category):
    d = document(raw)
    total = integer(d.get("TotalCount"), 10000)
    rows = d.get("Data")
    if (
        d.get("ErrCode") != 0
        or d.get("PageIndex") != page
        or d.get("PageSize") != 100
        or d.get("Expansion") != category
    ):
        raise ValueError("ETF公告分页身份错误")
    if not isinstance(rows, list) or len(rows) != min(100, max(0, total - (page - 1) * 100)):
        raise ValueError("ETF公告分页缺行或截断")
    result, keys = [], set()
    for row in rows:
        identity, stamp = row["ID"], day(row["PUBLISHDATEDesc"])
        if (
            row["FUNDCODE"] != code[:6]
            or not ARTICLE.fullmatch(identity)
            or identity in keys
            or len(row["TITLE"]) > 1024
        ):
            raise ValueError("ETF公告证券、ID或正文身份错误")
        keys.add(identity)
        result.append(dict(notice_id=identity, announced_date=stamp, title=row["TITLE"]))
    if any(a["announced_date"] < b["announced_date"] for a, b in zip(result, result[1:])):
        raise ValueError("ETF公告日期乱序")
    return total, result


def compact(body):
    return re.sub(r"\s+", "", body).replace(",", "")


def evidence(body, patterns):
    parts = []
    for pattern in patterns:
        for m in list(re.finditer(pattern, body))[:4]:
            parts.append(body[max(0, m.start() - 40) : m.end() + 120])
    value = "\n".join(dict.fromkeys(parts))
    if len(value) > 4096:
        raise ValueError("ETF必要证据摘录超过4096字")
    return value


def valuation(body, code, notice):
    t = compact(body)
    cny = re.search(
        r"(?:货币单位为|记账本位币为|记账本位币是)(?:中国法定货币)?人民币(?:元)?|以人民币为记账本位币", t
    )
    unit = re.search(
        r"基金份额净值.{0,60}(?:除以|÷|/).{0,20}基金份额(?:总数|总额|余额|所得数值)|基金份额净值.{0,80}(?:单位为|单位是)(?:人民币)?元",
        t,
    )
    foreign = re.search(r"(?:美元|港币|欧元)(?:基金)?份额|(?:美元|港币|欧元)(?:计价|现汇|现钞)", t)
    if not cny or not unit or foreign:
        return None
    return dict(
        valid_from=notice["announced_date"],
        valid_to=None,
        currency="CNY",
        nav_basis_shares="1",
        notice_id=notice["notice_id"],
        announced_date=notice["announced_date"],
        evidence_url=notice_url(code, notice["notice_id"]),
        evidence_excerpt=evidence(t, [cny.re.pattern, unit.re.pattern]),
        document_hash=hashlib.sha256(body.encode()).hexdigest(),
    )


def implemented(body, code, notice, discovered):
    t = compact(body)
    result = {k: v for k, v in discovered.items() if k != "discovery_ratio"}
    result.update(
        record_date=None,
        status="unconfirmed",
        ratio_new=None,
        ratio_old=None,
        pre_shares=None,
        post_shares=None,
        rounding_rule="unknown",
        snapshot_basis="unknown",
        sequence=0,
        notice_id=notice["notice_id"],
        announced_date=notice["announced_date"],
        evidence_url=notice_url(code, notice["notice_id"]),
        evidence_excerpt=evidence(
            t,
            [
                r"(?:拆分|折算)比例",
                r"(?:拆分|折算)前",
                r"(?:拆分|折算)后",
                r"变更登记",
                r"上进位|小数部分舍去",
            ],
        ),
        document_hash=hashlib.sha256(body.encode()).hexdigest(),
    )
    stamp = discovered["effective_date"]
    chinese_day = f"{int(stamp[:4])}年{int(stamp[5:7])}月{int(stamp[8:])}日"
    date_pattern = r"(?:" + re.escape(chinese_day) + "|" + re.escape(stamp) + ")"
    date_ready = re.search(
        date_pattern + r".{0,70}(?:进行了基金份额|完成了变更登记|实施折算|日终)", t
    ) or re.search(
        r"(?:拆分日|折算日|折算处理日|权益登记日)[（(]?(?:权益登记日|拆分当日|当日|即|[，,]){0,4}"
        + date_pattern, t
    )
    ratios = re.findall(
        r"(?:拆分|折算)比例(?:为|是|[:：])?([0-9]+(?:\.[0-9]+)?)(?:[:：]([0-9]+(?:\.[0-9]+)?))?", t
    )
    ratios += re.findall(
        r"按([0-9]+(?:\.[0-9]+)?)[:：]([0-9]+(?:\.[0-9]+)?)(?:的)?(?:拆分|折算)比例", t
    )
    before = re.search(
        r"(?:拆分|折算)前(?:的)?(?:本基金)?[，,]?基金份额(?:总额|总数)(?:为)?([0-9]+(?:\.[0-9]+)?)份", t
    )
    after = re.search(
        r"(?:拆分|折算)后(?:的)?(?:本基金)?[，,]?(?:基金份额(?:总额|总数))(?:为)?([0-9]+(?:\.[0-9]+)?)份",
        t,
    )
    if (
        not date_ready
        or not ratios or len(ratios) > 32
        or not before
        or not after
        or code[:6] not in t
        or "结果" not in notice["title"]
    ):
        return result
    old, new = ratios[0] if ratios[0][1] else ("1", ratios[0][0])
    old, new, pre, post = (precise(n, positive=True) for n in (old, new, before[1], after[1]))
    with localcontext() as context:
        context.prec = 80
        for a, b in ratios[1:]:
            a, b = (a, b) if b else ("1", a)
            if precise(a, positive=True) * new != precise(b, positive=True) * old:
                return result
        shown_old, shown_new = (Decimal(v) for v in discovered["discovery_ratio"].split(":"))
        if abs(new / old - shown_new / shown_old) > Decimal("0.000051"):
            return result
        rule = (
            "ceiling"
            if "上进位" in t
            else "floor"
            if "小数部分舍去" in t or "小数部分将被舍去" in t
            or "拆分后的基金份额采用截位法保留至整数位，不足1份部分归入基金资产" in t
            else "exact"
            if post == pre * new / old
            else "unknown"
        )
    if rule == "unknown":
        return result
    # SSE historical windows have been checked against the official end-of-day
    # series. SZSE historical windows currently reject access; do not infer its
    # snapshot alignment from SSE or from the announcement alone.
    result.update(
        status="implemented" if code.endswith(".SH") else "unconfirmed",
        ratio_new=decimal_text(new),
        ratio_old=decimal_text(old),
        pre_shares=decimal_text(pre),
        post_shares=decimal_text(post),
        rounding_rule=rule,
        snapshot_basis="confirmed" if code.endswith(".SH") else "unknown",
        event_type="split" if new >= old else "consolidation",
    )
    return result


def known_implementation(event):
    """A sourced result can explain an event while its daily alignment is unknown.

    This does not promote it to a calculable event: its original status and
    snapshot_basis remain unchanged, so adjusted_flow still rejects that date.
    """
    if any(event.get(k) is None for k in ("ratio_new", "ratio_old", "pre_shares", "post_shares")):
        return False
    try:
        converted_baseline(event["pre_shares"], [{**event, "status": "implemented", "snapshot_basis": "confirmed"}])
    except ValueError:
        return False
    return True


def same_conversion(body, notice, result):
    """Match a plan/restoration to this implemented event, never by proximity."""

    def subject(title):
        title = compact(title).split("关于")[-1]
        prefix = re.split(r"(?:基金)?份额(?:拆分|折算)", title, maxsplit=1)[0]
        return re.sub(r"(?:基金|实施|因)+$", "", prefix)

    a, b = subject(notice["title"]), subject(result["title"])
    if (
        len(a) < 10
        or a != b
        or re.search(r"红利再投资|份额转换|强制赎回|份额合并", notice["title"])
    ):
        return False
    stamp = result["effective_date"]
    t = compact(body)
    date_text = f"{int(stamp[:4])}年{int(stamp[5:7])}月{int(stamp[8:])}日"
    return bool(
        re.search(
            re.escape(date_text)
            + r".{0,25}(?:拆分|折算|登记|变更)|(?:拆分|折算|登记|变更).{0,25}"
            + re.escape(date_text),
            t,
        )
        or re.search(r"因份额(?:拆分|折算)暂停(?:申购|赎回|交易)", compact(notice["title"]))
        and re.search(re.escape(date_text) + r".{0,25}暂停(?:办理)?(?:申购|赎回|交易)", t)
    )


def discovery_matches(event, found):
    if not event or event["effective_date"] != found["effective_date"]:
        return False
    with localcontext() as context:
        context.prec = 80
        old, new = (Decimal(v) for v in found["discovery_ratio"].split(":"))
        return abs(
            Decimal(event["ratio_new"]) / Decimal(event["ratio_old"]) - new / old
        ) <= Decimal("0.000051")
