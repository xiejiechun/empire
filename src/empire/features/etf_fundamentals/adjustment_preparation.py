"""Audit collection and usable valuation/event evidence separately."""

from datetime import date

from empire.contracts.preparation import CheckEvidence
from empire.contracts.preparation_scope import PreparationScope
from empire.features.etf_fundamentals.adjustment_read import interval_context, read_context
from empire.features.etf_fundamentals.planning import scope as source_scope


def continuous_basis(context, code, start, end):
    """A period check must not accept only its last day's valid contract."""
    cursor = start.toordinal()
    for rule in sorted(context["rules"].get(code, []), key=lambda r: r["valid_from"]):
        if rule["currency"] != "CNY" or rule["nav_basis_shares"] <= 0:
            continue
        left = rule["valid_from"].toordinal()
        right = (rule["valid_to"] or end).toordinal()
        if left > cursor:
            return False
        if right >= cursor:
            cursor = right + 1
        if cursor > end.toordinal():
            return True
    return False


async def checks(query, request=None):
    scope = PreparationScope.parse(request)
    catalog = await query.directory.catalog(list(scope.codes) if scope.codes else None)

    def read(conn):
        last, _ = source_scope(conn, scope.end)
        first = scope.start or last[:4] + "-01-01"
        if first > last or not catalog or len(catalog) > 5000:
            raise ValueError("ETF事件数据准备范围无效")
        missing, unusable, unknown_basis, count = 0, 0, 0, 0
        for year in range(int(first[:4]), int(last[:4]) + 1):
            end = date.fromisoformat(min(last, f"{year}-12-31"))
            start = date.fromisoformat(max(first, f"{year}-01-01"))
            context = read_context(conn, start, end)
            for item in catalog:
                code = item["code"]
                evidence = interval_context(
                    context, code, date.fromordinal(start.toordinal() - 1), end
                )
                missing += int(not evidence["ready"])
                unusable += sum(
                    e["status"] != "implemented" or e["snapshot_basis"] != "confirmed"
                    for e in evidence["events"]
                )
                unknown_basis += int(not continuous_basis(context, code, start, end))
                count += 1
        return count, missing, unusable, unknown_basis

    count, missing, unusable, unknown_basis = await query.read(read)
    return (
        CheckEvidence(
            "coverage",
            "pass" if not missing else "fail",
            f"核查{count}证券年度，事件证明缺失或不匹配{missing}",
        ),
        CheckEvidence(
            "keys", "pass" if not missing else "fail", "逐年度键集合与完整事件正文摘要绑定"
        ),
        CheckEvidence(
            "fields",
            "pass" if not (unusable or unknown_basis) else "fail",
            f"未确认实施或快照事件{unusable}；区间计价依据不连续{unknown_basis}",
        ),
        CheckEvidence(
            "quality",
            "pass" if not (missing or unusable) else "fail",
            "实际比例、同一时点前后总份额、舍入及事件顺序用于校正；未知不填0",
        ),
        CheckEvidence(
            "freshness",
            "pass" if not missing else "fail",
            "只证明请求截止日的来源当前修订；历史按月轮转",
        ),
        CheckEvidence(
            "temporal",
            "fail",
            "公告日精度，当前修订不能严格历史时点回放",
            blocking=scope.purpose != "analysis",
            reason="source_limit",
        ),
    )
