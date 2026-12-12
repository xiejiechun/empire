import re
from datetime import date, timedelta
from html import unescape

BASE = "https://rl.fx678.com/index_week/"
START = date(2001, 6, 25)
TABLE = re.compile(r'<table\b[^>]*class="cjsj_tab(?: event)?"[^>]*>(.*?)</table>', re.S)
ROW = re.compile(r"<tr\b([^>]*)>(.*?)</tr>", re.S)
CELL = re.compile(r"<td\b([^>]*)>(.*?)</td>", re.S)
TAG = re.compile(r"<[^>]+>")


def plain(value):
    return " ".join(unescape(TAG.sub(" ", value)).split())


def value(raw):
    cleaned = plain(raw)
    return None if cleaned in ("", "--", "---") else cleaned


class WeekMismatch(ValueError):
    """The source served a different week for this address."""


def weekly_url(day):
    return BASE + day.strftime("%Y%m%d") + ".html"


def data_row(attrs, cells, clock):
    master = re.search(r'data-master="(\d+)"', attrs)
    level = re.search(r'data-level="(\d+)"', attrs)
    if not master or not level:
        raise ValueError("财经数据行缺少分组或重要性")
    if cells and "tab_time" in cells[0][0]:
        clock = plain(cells[0][1])
        cells = cells[2:]
    if not clock or len(cells) != 7:
        raise ValueError("财经数据时间或列数无效")
    link = re.search(r'href="/id/(\d+)\.html"[^>]*>(.*?)</a>', cells[0][1], re.S)
    if not link or f'id="{link[1]}"' not in cells[3][0]:
        raise ValueError("指标链接与公布值身份不符")
    parts = [plain(x) for x in re.split(r"\s{2,}", link[2].strip()) if plain(x) not in ("", "--")]
    if len(parts) < 2:
        raise ValueError("指标标题字段缺失")
    unit = parts.pop() if parts[-1].startswith(("(", "（")) else None
    if len(parts) == 1 and re.fullmatch(r"\d{1,2}月", parts[0]):
        region, period, title = None, parts, None
    else:
        region, *period, title = parts
    before = re.search(r"<em>(.*?)</em>", cells[1][1], re.S)
    return dict(
        region=region,
        period=" ".join(period),
        title=title,
        unit=unit,
        clock=clock,
        indicator_id=link[1],
        importance=int(level[1]),
        previous=value(cells[1][1].split("<span")[0]),
        unrevised=value(before[1]) if before else None,
        forecast=value(cells[2][1]),
        actual=value(cells[3][1]),
    ), clock


def narrative(cells):
    if len(cells) != 5:
        raise ValueError("财经事件列数无效")
    clock, region, location, rating, title = [body for _, body in cells]
    star = re.search(r"/star_(\d+)\.png", rating)
    if not plain(title):
        raise ValueError("财经事件正文缺失")
    return dict(
        clock=plain(clock),
        region=plain(region),
        location=value(location),
        importance=int(star[1]) if star else None,
        title=plain(title),
    )


def parse_week(body, monday):
    if monday.weekday() or len(body) > 12 * 1024 * 1024:
        raise ValueError("周历起点或大小无效")
    page = re.sub(r"<!--.*?-->", "", body.decode("utf-8"), flags=re.S)
    sunday = monday + timedelta(days=6)
    if f"本周（{monday:%Y/%m/%d}-{sunday:%Y/%m/%d}）" not in page:
        raise WeekMismatch("周历返回日期与请求不符")
    sections = TABLE.findall(page)
    if len(sections) != 15:
        raise ValueError("周历财经数据、假期或大事件表不完整")
    result = []
    for i, table in enumerate(sections):
        day = None if i == 7 else monday + timedelta(days=i if i < 7 else i - 8)
        category = "data" if i < 7 else "holiday" if i == 7 else "event"
        if day and not re.search(r"<th[^>]*>\s*" + day.isoformat() + r"\s", table):
            raise ValueError("周内日期顺序不符")
        clock, count, empty = None, 0, False
        rows = ROW.findall(table)
        if len(rows) != len(re.findall(r"<tr\b", table)) or len(rows) != table.count("</tr>"):
            raise ValueError("周历行标签不完整")
        for attrs, row in rows:
            cells = CELL.findall(row)
            if not cells and "<th" in row:
                continue
            if (
                category == "data"
                and 'class="unpublished"' in attrs
                and len(cells) == 1
                and not plain(row)
            ):
                continue
            marker = {"data": "暂无数据", "holiday": "暂无假期预告", "event": "暂无财经大事"}[
                category
            ]
            if len(cells) == 1 and plain(cells[0][1]) == marker:
                empty = True
                continue
            if category == "data":
                item, clock = data_row(attrs, cells, clock)
            else:
                item = narrative(cells)
            result.append(
                dict(category=category, event_date=day.isoformat() if day else None, **item)
            )
            count += 1
        if bool(count) == empty:
            raise ValueError("周历空表标记与实际记录不符")
    return result
