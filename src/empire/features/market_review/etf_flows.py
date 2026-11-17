"""Read-only ETF estimate readiness; missing semantics never become a cash flow."""

from collections import Counter
from decimal import Decimal

from sqlalchemy import text

from empire.features.etf_fundamentals.contract import digest, number
from empire.features.yuanhang_etf.contract import CATALOG_PROJECT
from empire.plugins.infra.collection_state import read_state


def estimate(pool, current, previous, nav, *, adjustments=None):
    from decimal import localcontext

    from empire.features.etf_fundamentals.adjustment_math import adjusted_flow, decimal_text

    missing = Counter(
        missing_shares=0, missing_nav=0, income_only=0, unknown_currency=0, event_review=0
    )
    amount, covered, candidates, adjusted = Decimal(0), 0, 0, 0
    details = []
    for code in pool:
        a, b, n = current.get(code), previous.get(code), nav.get(code)
        row = dict(code=code, amount_yuan=None, reason="", adjusted=False)
        details.append(row)
        if a is None or b is None:
            missing["missing_shares"] += 1
            row["reason"] = "缺少连续两日份额"
            continue
        if n is None or n.get("value_kind") == "nav" and n.get("unit_nav") is None:
            missing["missing_nav"] += 1
            row["reason"] = "缺少当日单位净值"
            continue
        if n.get("value_kind") != "nav":
            missing["income_only"] += 1
            row["reason"] = "收益口径，不能作为单位净值"
            continue
        candidates += 1
        evidence = (adjustments or {}).get(code, {})
        basis = evidence.get("basis")
        currency_ready = bool(
            basis and basis["currency"] == "CNY" and n.get("currency") in (None, "CNY")
        )
        event_ready = bool(evidence.get("ready"))
        missing["unknown_currency"] += int(not currency_ready)
        missing["event_review"] += int(not event_ready)
        if not currency_ready or not event_ready:
            row["reason"] = "、".join(
                reason
                for valid, reason in (
                    (currency_ready, "币种及每份单位未核实"),
                    (event_ready, "事件覆盖未核实"),
                )
                if not valid
            )
            continue
        try:
            calculation = adjusted_flow(
                b, a, n["unit_nav"], evidence["events"], nav_basis_shares=basis["nav_basis_shares"]
            )
        except ValueError as exc:
            missing["event_review"] += 1
            row["reason"] = str(exc)
            continue
        with localcontext() as ctx:
            ctx.prec = 80
            amount += Decimal(calculation["amount_yuan"])
        row.update(
            calculation,
            basis_notice_id=basis["notice_id"],
            basis_url=basis["evidence_url"],
            events=[
                {
                    k: e[k]
                    for k in (
                        "event_key",
                        "effective_date",
                        "ratio_new",
                        "ratio_old",
                        "pre_shares",
                        "post_shares",
                        "rounding_rule",
                        "notice_id",
                        "evidence_url",
                    )
                }
                for e in evidence["events"]
            ],
        )
        covered += 1
        adjusted += int(calculation["adjusted"])
    return dict(
        amount_yuan=decimal_text(amount) if covered else None,
        covered_count=covered,
        candidate_count=candidates,
        target_count=len(pool),
        adjusted_count=adjusted,
        missing=dict(missing),
        details=details,
    )


def read_etf_flows(conn, selected, previous, calendar, namespace):
    empty = dict(
        current=None,
        previous=None,
        basis="按当前ETF目录回看",
        catalog_hash=None,
        issue="ETF归档数据尚未准备",
    )
    if previous is None:
        return empty
    before = None
    for ordinal in range(previous.toordinal() - 1, min(calendar).toordinal() - 1, -1):
        from datetime import date

        d = date.fromordinal(ordinal)
        if d not in calendar:
            break
        if calendar[d]:
            before = d
            break
    if before is None:
        return {**empty, "issue": "前两交易日历不足"}
    catalog = [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT unified_code AS code,name,native_market "
                "FROM yuanhang_etf WHERE active=TRUE ORDER BY unified_code LIMIT 5001"
            )
        ).mappings()
    ]
    state = read_state(conn, namespace, CATALOG_PROJECT, "ths_yuanhang")
    if (
        not catalog
        or len(catalog) > 5000
        or state.get("catalog_hash") != digest(catalog)
        or state.get("count") != len(catalog)
    ):
        return {**empty, "issue": "当前ETF目录集合证明不匹配"}
    dates = [selected.isoformat(), previous.isoformat(), before.isoformat()]
    args = dict(d0=dates[0], d1=dates[1], d2=dates[2])
    facts = (
        conn.execute(
            text(
                "SELECT unified_code,share_date,source,name,total_shares,source_group,source_type "
                "FROM etf_daily_share WHERE share_date IN (:d0,:d1,:d2) ORDER BY share_date,source,unified_code LIMIT 30001"
            ),
            args,
        )
        .mappings()
        .all()
    )
    if len(facts) > 30000:
        return {**empty, "issue": "ETF份额集合超过查询上限"}
    groups = {(s, d): [] for s in ("sse", "szse") for d in dates}
    for r in facts:
        group = (r["source"], r["share_date"].isoformat())
        if group not in groups:
            return {**empty, "issue": "ETF份额来源异常"}
        groups[group].append(
            [
                r["unified_code"],
                r["name"],
                number(r["total_shares"]),
                r["source_group"],
                r["source_type"],
            ]
        )
    heads = {
        (r["source"], r["share_date"].isoformat()): r
        for r in conn.execute(
            text(
                "SELECT * FROM etf_share_day "
                "WHERE share_date IN (:d0,:d1,:d2) ORDER BY source,share_date LIMIT 7"
            ),
            args,
        ).mappings()
    }
    shares, invalid = {d: {} for d in dates}, 0
    for group, rows in groups.items():
        h = heads.get(group)
        if h is None or (
            h["contract_version"],
            h["row_count"],
            h["key_hash"],
            h["content_hash"],
        ) != (1, len(rows), digest([r[0] for r in rows]), digest(rows)):
            invalid += 1
            continue
        shares[group[1]].update({r[0]: r[2] for r in rows})
    nav = {dates[0]: {}, dates[1]: {}}
    records = (
        conn.execute(
            text(
                "SELECT unified_code,nav_date,value_kind,unit_nav,currency FROM etf_daily_nav "
                "WHERE nav_date IN (:d0,:d1) ORDER BY nav_date,unified_code LIMIT 10001"
            ),
            args,
        )
        .mappings()
        .all()
    )
    if len(records) > 10000:
        return {**empty, "issue": "ETF净值集合超过查询上限"}
    for r in records:
        nav[r["nav_date"].isoformat()][r["unified_code"]] = r
    pool = [r["code"] for r in catalog]
    from empire.features.etf_fundamentals.adjustment_read import interval_context, read_context

    context = read_context(conn, before, selected)
    current_context = {code: interval_context(context, code, previous, selected) for code in pool}
    previous_context = {code: interval_context(context, code, before, previous) for code in pool}
    result = dict(
        current=estimate(
            pool, shares[dates[0]], shares[dates[1]], nav[dates[0]], adjustments=current_context
        ),
        previous=estimate(
            pool, shares[dates[1]], shares[dates[2]], nav[dates[1]], adjustments=previous_context
        ),
        basis=empty["basis"],
        catalog_hash=digest(catalog),
        issue=f"{invalid}个来源日期未具备完整份额证明" if invalid else "",
    )

    names = {r["code"]: r["name"] for r in catalog}
    for key in ("current", "previous"):
        for item in result[key]["details"]:
            item["name"] = names.get(item["code"], item["code"])
    return result
