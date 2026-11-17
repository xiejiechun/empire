"""Batch, content-bound event proofs and date-applicable valuation evidence."""

from collections import defaultdict
from datetime import date

from sqlalchemy import text

from empire.features.etf_fundamentals.adjustment_contract import CONTRACT, EVENT_FIELDS
from empire.features.etf_fundamentals.adjustment_dataset import record_values
from empire.features.etf_fundamentals.contract import START, digest


def read_context(conn, first, last):
    """Read at most two annual groups for a two-day review, with no N+1 SQL."""
    if last.year - first.year not in (0, 1):
        raise ValueError("ETF复盘事件范围最多跨两个年度")
    args = dict(a=first.year, b=last.year, first=first, last=last)
    heads = (
        conn.execute(
            text(
                "SELECT * FROM etf_share_event_year WHERE event_year BETWEEN :a AND :b "
                "ORDER BY unified_code,event_year LIMIT 10001"
            ),
            args,
        )
        .mappings()
        .all()
    )
    rows = (
        conn.execute(
            text(
                "SELECT unified_code,"
                + ",".join(EVENT_FIELDS)
                + " FROM etf_share_adjustment_event WHERE effective_date BETWEEN "
                "MAKEDATE(:a,1) AND DATE_SUB(MAKEDATE(:b+1,1),INTERVAL 1 DAY) "
                "ORDER BY unified_code,effective_date,event_key LIMIT 20001"
            ),
            args,
        )
        .mappings()
        .all()
    )
    basis = (
        conn.execute(
            text(
                "SELECT unified_code,valid_from,valid_to,currency,nav_basis_shares,notice_id,"
                "announced_date,evidence_url,document_hash FROM etf_valuation_basis "
                "WHERE valid_from<=:last AND (valid_to IS NULL OR valid_to>=:first) "
                "ORDER BY unified_code,valid_from LIMIT 10001"
            ),
            args,
        )
        .mappings()
        .all()
    )
    if len(heads) > 10000 or len(rows) > 20000 or len(basis) > 10000:
        raise ValueError("ETF复盘事件或计价依据超过有界查询上限")
    events, rules, proven = defaultdict(list), defaultdict(list), {}
    retained = 0
    for row in rows:
        item = record_values(row, EVENT_FIELDS)
        retained += sum(len(str(v).encode()) for v in item.values())
        if retained > 16 * 1024 * 1024:
            raise ValueError("ETF复盘事件证据超过16MiB")
        events[(row["unified_code"], row["effective_date"].year)].append(item)
    for h in heads:
        key = (h["unified_code"], h["event_year"])
        items = events[key]
        proven[key] = (
            h["contract_version"] == CONTRACT
            and h["verified_from"].isoformat() == max(START, f"{h['event_year']}-01-01")
            and h["row_count"] == len(items)
            and h["key_hash"] == digest([e["event_key"] for e in items])
            and h["content_hash"] == digest(items)
            and h["unresolved_count"] == 0
            and h["verified_through"]
        )
    for r in basis:
        rules[r["unified_code"]].append(dict(r))
    return dict(events=events, rules=rules, proven=proven)


def interval_context(context, code, previous, selected):
    first = date.fromordinal(previous.toordinal() + 1)
    applicable = [
        r
        for r in context["rules"].get(code, [])
        if r["valid_from"] <= selected and (r["valid_to"] is None or r["valid_to"] >= selected)
    ]
    basis = max(applicable, key=lambda r: r["valid_from"], default=None)
    ready, events = True, []
    for year in range(first.year, selected.year + 1):
        end = min(selected, date(year, 12, 31))
        through = context["proven"].get((code, year))
        ready &= bool(through and through >= end)
        events.extend(
            e
            for e in context["events"].get((code, year), [])
            if previous.isoformat() < e["effective_date"] <= selected.isoformat()
        )
    return dict(
        basis=basis,
        ready=ready,
        events=sorted(events, key=lambda e: (e["effective_date"], e["sequence"])),
    )
