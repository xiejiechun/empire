from decimal import Decimal
from pickle import dumps, loads

import pytest

from empire.features.commodity import native
from empire.features.world_index import contract
from empire.sources.yuanhang_wire import EmptyHistoryResponse


def test_three_dashboard_panels_and_native_identities():
    groups = list(contract.REGIONS.values())
    assert sorted(map(len, groups)) == [4, 8, 8, 8]
    assert set(contract.PRODUCTS) == {code for group in groups for code in group}
    assert len(contract.PRODUCTS) == 28
    assert set(contract.PRODUCTS) - set(contract.LIVE_MARKET.PRODUCTS) == {
        "XIN9",
        "CN0Y",
        "HSCEI",
        "HSCCI",
    }
    assert contract.identity("DJI") == "UFIIDJI"
    assert contract.identity("YM0Y") == "UCTFYM0Y"
    assert contract.identity("NK0W") == "UCMNNK0W"


def test_nikkei_close_and_source_date(monkeypatch):
    row = {1: 20261127, 7: None, 8: None, 9: None, 11: Decimal("58725"), 13: None, 19: None}
    table = dict(extra={5: "UCMNNK0W"}, fields=[(f,) for f in row], rows=[row])
    monkeypatch.setattr(native, "decode_response", lambda *a, **kw: [table])
    args = (b"", 1000, "NK0W", 20261127, 20261127)
    assert native.history(*args, "UCMNNK0W", 60000, contract.daily_values) == [
        ["2026-11-27", None, None, None, "58725", None, None]
    ]
    with pytest.raises(ValueError):
        native.history(*args, "UFIIN225", 60000, contract.daily_values)
    error = loads(dumps(EmptyHistoryResponse(1, 210)))
    assert (error.instance, error.request_id) == (1, 210)


async def test_truncated_dow_history_recovers_verified_prefix(monkeypatch):
    from empire.features.world_index.tasks import DailyCollector

    calls = []

    async def fetch(task, codes, *, first, last, reservation):
        calls.append((first, last))
        days = ["1926-12-10"] if len(calls) == 1 else ["1900-01-01", "1926-12-09"]
        return [[day, None, None, None, "1", None, None] for day in days]

    monkeypatch.setattr(native, "fetch", fetch)
    rows = await DailyCollector().history("DJI", "1900-01-01", "2026-11-27", None)
    assert [row[0] for row in rows] == ["1900-01-01", "1926-12-09", "1926-12-10"]
    assert calls[-1] == ("1900-01-01", "1926-12-09")
