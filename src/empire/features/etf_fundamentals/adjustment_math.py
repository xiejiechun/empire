"""Convert outstanding shares to comparable units using implemented source events."""

from decimal import Decimal, InvalidOperation, localcontext


def precise(value, *, positive=False):
    """Event parameters support DECIMAL(38,18), without float conversion."""
    if type(value) not in (str, int, Decimal):
        raise ValueError("ETF折算参数须为精确数值")
    try:
        n = Decimal(value)
        with localcontext() as context:
            context.prec = 80
            if (
                not n.is_finite()
                or abs(n) >= Decimal(10) ** 20
                or n != n.quantize(Decimal("1e-18"))
                or positive
                and n <= 0
            ):
                raise ValueError("ETF折算参数超界或非正数")
        return n
    except InvalidOperation:
        raise ValueError("ETF折算参数无效") from None


def decimal_text(value):
    with localcontext() as context:
        context.prec = 80
        return format(value.normalize(), "f") if value else "0"


def converted_baseline(previous_shares, events):
    """Events are already verified and ordered for the two source snapshots.

    Actual pre/post totals remove aggregate account rounding. They do not
    replace previous-day shares: same-day creations still convert to end units.
    Unknown event order or missing rounding evidence is a hard exclusion.
    """
    with localcontext() as context:
        context.prec = 80
        baseline = precise(previous_shares)
        if baseline < 0 or not isinstance(events, (list, tuple)) or len(events) > 32:
            raise ValueError("ETF折算基准或事件上限无效")
        previous_key, seen = None, set()
        for event in events:
            identity = event["event_key"]
            key = (event["effective_date"], event["sequence"])
            if identity in seen or previous_key is not None and key <= previous_key:
                raise ValueError("ETF折算事件重复或时序不明")
            seen.add(identity)
            previous_key = key
            if event["status"] != "implemented" or event["snapshot_basis"] != "confirmed":
                raise ValueError("ETF折算尚未实施或份额快照边界未确认")
            if event["event_type"] == "cash_dividend":
                continue
            if event["event_type"] not in ("split", "consolidation"):
                raise ValueError("ETF非申赎变动类型尚无可用校正规则")
            new = precise(event["ratio_new"], positive=True)
            old = precise(event["ratio_old"], positive=True)
            ratio = new / old
            before, after = event.get("pre_shares"), event.get("post_shares")
            if (before is None) != (after is None):
                raise ValueError("ETF折算实际前后份额必须成对")
            rounding = Decimal(0)
            if before is not None:
                before, after = precise(before, positive=True), precise(after, positive=True)
                rounding = after - before * ratio
                rule = event["rounding_rule"]
                if (
                    rule not in ("ceiling", "floor", "nearest", "exact")
                    or rule == "exact"
                    and rounding != 0
                    or rule == "ceiling"
                    and rounding < 0
                    or rule == "floor"
                    and rounding > 0
                ):
                    raise ValueError("ETF折算实际数量与公告舍入规则冲突")
            elif event["rounding_rule"] != "exact" or ratio != ratio.to_integral_value():
                raise ValueError("ETF折算缺实际数量，不能界定逐户舍入误差")
            baseline = baseline * ratio + rounding
        if baseline < 0:
            raise ValueError("ETF校正后份额基准为负")
        return decimal_text(baseline)


def adjusted_flow(previous_shares, current_shares, unit_nav, events, *, nav_basis_shares="1"):
    """One calculation path for both no-event and adjusted intervals."""
    with localcontext() as context:
        context.prec = 80
        baseline = converted_baseline(previous_shares, events)
        current, nav = precise(current_shares), precise(unit_nav, positive=True)
        basis = precise(nav_basis_shares, positive=True)
        if current < 0:
            raise ValueError("ETF本日总份额为负")
        delta = current - Decimal(baseline)
        return dict(
            previous_shares=decimal_text(precise(previous_shares)),
            baseline_shares=baseline,
            current_shares=decimal_text(current),
            net_shares=decimal_text(delta),
            unit_nav=decimal_text(nav),
            nav_basis_shares=decimal_text(basis),
            amount_yuan=decimal_text(delta * nav / basis),
            adjusted=any(e["event_type"] != "cash_dividend" for e in events),
        )
