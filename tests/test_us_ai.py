from datetime import datetime

import pytest

from empire.features.us_ai import contract


@pytest.mark.parametrize(("instant", "expected"), [
    ("2026-12-04T21:29:00+00:00", "2026-12-03"),
    ("2026-12-04T21:30:00+00:00", "2026-12-04"),
    ("2026-06-05T20:29:00+00:00", "2026-06-04"),
    ("2026-06-05T20:30:00+00:00", "2026-06-05"),
])
def test_day_cutoff_uses_new_york_time(instant, expected):
    assert contract.cutoff(datetime.fromisoformat(instant)) == expected


def test_scope_and_native_fields():
    assert len(contract.PRODUCTS) == 12
    assert contract.identity("NVDA") == "UNQQNVDA"
    assert contract.identity("TSM") == "UNYNTSM"
    assert contract.daily_values([5, 7, 3, 6, 10, None]) == ["5", "7", "3", "6", "10", None]
    assert contract.daily_values(["1128.70", "1143.16", "1023.65", "1145.36", 60694113, None])[:4] == [
        "1128.7", "1143.16", "1023.65", "1145.36",
    ]
    with pytest.raises(ValueError):
        contract.daily_values([5, 7, 3, 0, 10, None])
    assert contract.daily_values(["23.97", "23.91", "24.10", "24.03", 3102, 0])[:4] == [
        "23.97", "23.91", "24.1", "24.03",
    ]
    for invalid in ([5, -4, 3, 6, 10, None], [5, 7, 3, 6, -1, None]):
        with pytest.raises(ValueError):
            contract.daily_values(invalid)
