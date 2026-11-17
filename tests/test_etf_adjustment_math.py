from decimal import Decimal

import pytest

from empire.features.etf_fundamentals.adjustment_math import adjusted_flow, converted_baseline


def event(**changes):
    return dict(
        event_key="result-1",
        effective_date="2022-08-26",
        sequence=0,
        status="implemented",
        snapshot_basis="confirmed",
        event_type="split",
        ratio_new="2",
        ratio_old="1",
        pre_shares=None,
        post_shares=None,
        rounding_rule="exact",
        **changes,
    )


def altered(**changes):
    return {**event(), **changes}


def test_fixed_example_and_zero_flow_without_default_decimal_rounding():
    assert adjusted_flow("100000000", "204000000", "0.5", [event()])["amount_yuan"] == "2000000"
    assert adjusted_flow("100000000", "200000000", "0.5", [event()])["amount_yuan"] == "0"
    assert adjusted_flow("100000000", "104000000", "0.5", [])["amount_yuan"] == "2000000"


def test_actual_totals_remove_holder_rounding_and_preserve_same_day_creation_units():
    # Official 510500 2022-08-26 totals, independent source arithmetic:
    # Actual aggregate totals carry the holder-level rounding residual.
    e = altered(
        ratio_new="1.14539",
        pre_shares="5173467244",
        post_shares="5925768617",
        rounding_rule="ceiling",
    )
    assert adjusted_flow("5173467244", "5925768617", "6.2977", [e])["amount_yuan"] == "0"
    # If one million old units were created before end-of-day conversion,
    # their end-unit equivalent is 1,145,390, valued at the post-event NAV.
    result = adjusted_flow("5172467244", "5925768617", "6.2977", [e])
    assert result["net_shares"] == "1145390"
    assert result["amount_yuan"] == "7213322.603"


def test_reverse_conversion_exact_actual_totals_and_multiple_events():
    e = altered(
        event_type="consolidation",
        ratio_new="0.28032483",
        pre_shares="2966093841",
        post_shares="831467244",
        rounding_rule="floor",
    )
    assert adjusted_flow("2966093841", "831467244", "8.1198", [e])["amount_yuan"] == "0"
    second = altered(event_key="result-2", effective_date="2022-08-29", ratio_new="3")
    assert converted_baseline("100", [event(), second]) == "600"
    cash = altered(event_type="cash_dividend")
    assert adjusted_flow("100", "101", "2", [cash])["amount_yuan"] == "2"


@pytest.mark.parametrize(
    "changes",
    [
        dict(status="planned"),
        dict(snapshot_basis="unknown"),
        dict(event_type="reinvestment"),
        dict(ratio_new="0"),
        dict(ratio_new="NaN"),
        dict(ratio_new=1.14539),
        dict(pre_shares="100"),
        dict(rounding_rule="ceiling"),
        dict(ratio_new="1.1454"),
        dict(pre_shares="100", post_shares="199", rounding_rule="ceiling"),
    ],
)
def test_unknown_or_conflicting_evidence_excludes_instead_of_fabricating(changes):
    with pytest.raises(ValueError):
        converted_baseline("100", [altered(**changes)])


def test_duplicate_and_unordered_events_rejected():
    with pytest.raises(ValueError, match="时序|重复"):
        converted_baseline("100", [event(), event()])
    with pytest.raises(ValueError, match="时序|重复"):
        converted_baseline("100", [event(), altered(event_key="other")])


def test_precise_large_quantity_and_per_hundred_share_nav():
    previous = "999999999999999999.123456789"
    current = "999999999999999999.123456790"
    result = adjusted_flow(previous, current, "100", [], nav_basis_shares="100")
    assert Decimal(result["amount_yuan"]) == Decimal("0.000000001")
