"""Economic releases with verified dates eligible for the index chart."""

from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from empire.features.fx678_calendar.dataset import ACTIVE


def layer(row):
    title, country = row["title"] or "", row["region"]
    if country == "美国":
        if (
            row["category"] == "event"
            and ("美联储" in title or "FOMC" in title)
            and "公布利率决议" in title
        ):
            return "利率"
        if row["category"] == "data" and "联邦基金利率目标" in title and row["clock"] != "00:00":
            return "利率"
        if title in ("非农就业人口变动季调后", "季调后非农就业人口变动", "非农就业人口变动"):
            return "非农"
    if country == "中国" and ("贷款市场报价利率" in title or "LPR" in title):
        return "利率"
    if (
        country == "中国"
        and ("7天" in title or "7天期" in title or "七天" in title)
        and "逆回购" in title
        and "利率" in title
    ):
        try:
            if Decimal(row["actual"]) != Decimal(row["previous"]):
                return "利率"
        except (InvalidOperation, TypeError):
            pass
    if country in ("中国", "美国") and "CPI" in title and ("年率" in title or "月率" in title):
        return "CPI"
    return None


def chart_events(engine, first: date, end: date):
    sql = text(
        "SELECT e.event_date AS day,e.category,e.clock,e.region,e.title,e.period,e.unit,"
        "e.previous,e.forecast,e.actual "
        + ACTIVE
        + " WHERE e.event_date BETWEEN :first AND :end AND e.region IN ('中国','美国') "
        "AND (e.title LIKE '%利率%' OR e.title LIKE '%LPR%' OR e.title LIKE '%非农%' "
        "OR e.title LIKE '%CPI%') ORDER BY e.event_date,e.row_no"
    )
    with engine.connect() as conn:
        return [
            dict(row, layer=kind)
            for row in conn.execute(sql, dict(first=first, end=end)).mappings()
            if (kind := layer(row))
        ]
