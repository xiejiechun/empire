"""Resolve individually reviewed overseas/A-share relationships against the current archive."""
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from sqlalchemy import bindparam, text

from empire.features.us_ai.api import PRODUCTS

from .theme_history import quotes
from .theme_investment import fill_financials

PATHS = json.loads(Path(__file__).with_name("overseas_links.json").read_text("utf-8"))
COMMERCIAL = {
    "点名供货", "点名客户", "点名合作", "点名订单", "平台订单", "平台量产", "产品应用", "间接供应",
}


def reviewed_key(code, theme, parent, category, digest):
    return code, theme, parent or "", category, digest


def link_key(link):
    return reviewed_key(link["code"], link["theme"], link["parent"], link["category"], link["reason_hash"])


def current_evidence(conn, links):
    codes = sorted({link["code"] for link in links})
    themes = sorted({link["theme"] for link in links})
    if not codes:
        return {}
    query = text("""
        SELECT s.unified_code,s.name,d.name AS theme,p.name AS parent,c.name AS category,r.reason,
               COALESCE(r.updated_at,d.source_updated_at) AS source_date
        FROM theme_detail d JOIN theme_stock s USING(theme_id)
        JOIN theme_stock_reason r USING(theme_id, unified_code)
        JOIN theme_category c ON c.theme_id=r.theme_id AND c.category_id=r.category_id
        LEFT JOIN theme_category p ON p.theme_id=c.theme_id AND p.category_id=c.parent_id
        WHERE d.name IN :themes AND s.unified_code IN :codes
        ORDER BY source_date,r.relation_id
    """).bindparams(bindparam("codes", expanding=True), bindparam("themes", expanding=True))
    expected = {link_key(link) for link in links}
    records = {}
    for row in conn.execute(query, dict(themes=themes, codes=codes)).mappings():
        digest = hashlib.sha256(row["reason"].strip().encode()).hexdigest()
        key = reviewed_key(row["unified_code"], row["theme"], row["parent"], row["category"], digest)
        if key in expected:
            records[key] = dict(row)
    return records


def pair_is_current(conn, symbol, code):
    links = [link for path in PATHS for link in path["links"]
             if symbol in link["symbols"] and code == link["code"]]
    return bool(current_evidence(conn, links))


def map_paths(records):
    paths = []
    for spec in PATHS:
        members = {s: defaultdict(list) for s in spec["symbols"]}
        pending = dict.fromkeys(spec["symbols"], 0)
        for link in spec["links"]:
            record = records.get(link_key(link))
            for symbol in link["symbols"]:
                if record is None:
                    pending[symbol] += 1
                    continue
                members[symbol][link["code"]].append(dict(
                    theme=record["theme"], parent=record["parent"], category=record["category"],
                    reason=record["reason"], source_date=record["source_date"],
                    kind=link["kind"], role=link["role"], commercial=link["kind"] in COMMERCIAL,
                ))
        paths.append({**{k: v for k, v in spec.items() if k != "links"}, "members": members, "pending": pending})
    return paths


def read_mapping(conn, cutoff):
    evidence = current_evidence(conn, [link for path in PATHS for link in path["links"]])
    stocks = {r["unified_code"]: dict(unified_code=r["unified_code"], name=r["name"]) for r in evidence.values()}
    day = conn.scalar(text("SELECT MAX(trade_date) FROM yuanhang_daily_price WHERE trade_date<=:cutoff"),
                      {"cutoff": cutoff})
    members = list(stocks.values())
    if day and members:
        quotes(conn, members, day)
        fill_financials(conn, members, day)
    return dict(paths=map_paths(evidence), stocks=stocks, domestic_day=day,
                names={s: entry[2] for s, entry in PRODUCTS.items()})
