"""Parse the PBC tender directory and dated operation clauses, never monthly totals."""

import re
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin

BASE = "https://www.pbc.gov.cn/zhengcehuobisi/125207/125213/125431/5492845/"
START = BASE + "index.html"
TITLE = re.compile(r"公开市场买断式逆回购招标公告\s*[\[〔【](\d{4})[\]〕】]\s*第\s*(\d+)\s*号")
CN_DATE = r"(\d{4})年(\d{1,2})月(\d{1,2})日"


def identity(title):
    match = TITLE.fullmatch(title.strip())
    return f"{match[1]}-{int(match[2])}" if match else None


class Directory(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self.next = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag != "a" or attrs.get("istitle") != "true":
            return
        url = urljoin(BASE, attrs["href"])
        if not re.fullmatch(re.escape(BASE) + r"\d+/index\.html", url):
            raise ValueError("公告链接不在央行栏目内")
        self.items.append((url, attrs["title"].strip()))


def page(body, number):
    s = body.decode("utf-8-sig")
    parser = Directory()
    parser.feed(s)
    flat = re.sub(r"\s+", "", unescape(re.sub("<[^>]+>", "", s)))
    info = re.search(r"总记录数[:：](\d+)[,，]每页显示(\d+)条记录[,，]当前页[:：](\d+)/(\d+)", flat)
    if not info:
        raise ValueError("缺少央行栏目分页统计")
    total, size, current, pages = map(int, info.groups())
    if (
        size != 20
        or number != current
        or pages != (total + size - 1) // size
        or len(parser.items) != min(size, total - (number - 1) * size)
        or len(dict(parser.items)) != len(parser.items)
    ):
        raise ValueError("央行分页集合或数量不符")
    for url, title in parser.items:
        if "买断式逆回购招标公告" in title and not identity(title):
            raise ValueError("买断式招标公告编号无法识别")
    link = re.search(r'tagname="([^"]+)"[^>]*>下一页</a>', s)
    next_url = urljoin(BASE, link[1]) if current < pages and link else None
    if current < pages and not re.fullmatch(
        re.escape(BASE) + rf"[a-zA-Z0-9_-]+-{current + 1}\.html", next_url or ""
    ):
        raise ValueError("央行下一页缺失或越界")
    return total, parser.items, next_url


def parse_notice(body, title, url):
    key = identity(title)
    if not key or not re.fullmatch(re.escape(BASE) + r"\d+/index\.html", url):
        raise ValueError("不是央行买断式逆回购招标公告")
    s = body.decode("utf-8-sig")
    headline = re.search(r"<h2\b[^>]*>(.*?)</h2>", s, re.S | re.I)
    if not headline or identity(unescape(re.sub("<[^>]+>", "", headline[1]))) != key:
        raise ValueError("公告标题与目录身份不符")
    pars = [
        re.sub(r"\s+", "", unescape(re.sub("<[^>]+>", "", raw)))
        for raw in re.findall(r"<p\b[^>]*>(.*?)</p>", s, re.S | re.I)
    ]
    content = "".join(pars)
    ops = re.findall(
        CN_DATE + r"[，,]中国人民银行[^。]{0,150}?开展([\d,.]+)亿元买断式逆回购操作", content
    )
    terms = re.findall(r"期限为(\d+)个月[（(](\d+)天[）)]", content)
    dates = re.findall(r"到期日为" + CN_DATE, content)
    signed = re.findall(r"中国人民银行公开市场业务操作室" + CN_DATE, content)
    table_terms = re.findall(r"(\d+)个月[（(](\d+)天[）)]([\d,.]+)亿元", content)
    if (
        len(ops) != 1
        or (len(terms) != 1 if not table_terms else bool(terms or dates))
        or len(signed) != 1
        or len(dates) > 1
        or ("到期日" in content and not dates)
    ):
        raise ValueError("公告操作、期限或日期不完整")
    year, month, day, amount = ops[0]
    business_day = date(int(year), int(month), int(day))
    published = date(*map(int, signed[0]))
    tranches = table_terms or [(*terms[0], amount)]
    if len({int(t[0]) for t in tranches}) != len(tranches) or sum(
        Decimal(t[2].replace(",", "")) for t in tranches
    ) != Decimal(amount.replace(",", "")):
        raise ValueError("公告期限重复或分项金额与总量不符")
    return [_tranche(key, url, business_day, published, dates, *item) for item in tranches]


def _tranche(key, url, business_day, published, dates, months, days, amount):
    months, days = int(months), int(days)
    money = Decimal(amount.replace(",", ""))
    if not 0 < days <= 366 or not 0 < months <= 12 or money <= 0 or business_day < published:
        raise ValueError("公告日期、期限或金额异常")
    nominal = business_day + timedelta(days=days)
    announced = date(*map(int, dates[0])) if dates else None
    if announced and announced != nominal:
        raise ValueError("操作日加公告天数与明示到期日不符")
    return dict(
        notice_id=key,
        notice_url=url,
        published_on=published.isoformat(),
        operation_on=business_day.isoformat(),
        amount_yi=format(money, "f"),
        term_months=months,
        term_days=days,
        nominal_due_on=nominal.isoformat(),
        announced_due_on=announced.isoformat() if announced else None,
    )
