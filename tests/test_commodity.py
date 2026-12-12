import struct
from datetime import datetime
from decimal import Decimal

import pytest

from empire.core.time import CHINA
from empire.features.commodity import contract, native
from empire.features.commodity.contract import PRODUCTS, cutoff, identity, number
from empire.features.commodity.query import lookup
from empire.features.repo_market import contract as repo


def test_fixed_scope_and_distinct_markets():
    assert len(PRODUCTS) == 9
    assert identity("AUUSDO") == "UCMCAUUSDO" and lookup("AG9999") == "UCFSag9999"
    assert lookup("CL0Y") != lookup("WBS0Y")
    with pytest.raises(ValueError):
        lookup("XAUUSD")


def test_native_history_fields_and_returned_market(monkeypatch):
    raw = {
        1: 20261127,
        7: Decimal("-1.2"),
        8: Decimal("2"),
        9: Decimal("-3"),
        11: Decimal("-0.5"),
        13: Decimal(0),
        19: None,
    }
    table = dict(extra={5: "UCXFHG0W"}, fields=[(f,) for f in raw], rows=[raw])
    monkeypatch.setattr(native, "decode_response", lambda *a, **kw: [table])
    assert native.history(b"", 1000, "HG0W", 20261127, 20261127) == [
        ["2026-11-27", "-1.2", "2", "-3", "-0.5", "0", None]
    ]
    with pytest.raises(ValueError):
        native.history(b"", 1000, "GC0W", 20261127, 20261127)
    with pytest.raises(ValueError):
        number("NaN")
    assert cutoff(datetime(2026, 11, 28, 8, 59, tzinfo=CHINA)) == "2026-11-26"
    assert cutoff(datetime(2026, 11, 28, 9, tzinfo=CHINA)) == "2026-11-27"


@pytest.mark.parametrize(
    ("raw_prices", "expected"),
    [
        (
            [None, "58.830", "56.840", "58.350", "150267", "0"],
            [None, "58.83", "56.84", "58.35", "150267", "0"],
        ),
        ([None, None, None, None, "0", None], [None, None, None, None, "0", None]),
        ([None, "58.830", "56.840", None, "150267", "0"], None),
    ],
)
def test_oil_source_nulls(monkeypatch, raw_prices, expected):
    raw = {1: 20150713, **dict(zip((7, 8, 9, 11, 13, 19), raw_prices, strict=True))}
    table = dict(extra={5: "UCMSBRN0Y"}, fields=[(f,) for f in raw], rows=[raw])
    monkeypatch.setattr(native, "decode_response", lambda *a, **kw: [table])
    if expected is None:
        with pytest.raises(ValueError):
            native.history(b"", 1000, "BRN0Y", 20150713, 20150713)
    else:
        assert native.history(b"", 1000, "BRN0Y", 20150713, 20150713) == [["2015-07-13", *expected]]

@pytest.mark.parametrize(("market", "code", "reference", "volume"), [
    (contract, "BRN0Y", None, None),
    (repo, "204001", Decimal("1.1650"), 0),
])
def test_live_quote_with_missing_latest(monkeypatch, market, code, reference, volume):
    row = dict.fromkeys(contract.LIVE_FIELDS)
    row.update({5: market.PRODUCTS[code][0] + code, 55: market.PRODUCTS[code][2],
                6: reference, 13: volume})
    table = {"fields": [(field,) for field in row], "rows": [row]}
    monkeypatch.setattr(native, "decode_table", lambda *a, **kw: table)
    packet = struct.pack("<HiIHiBI", 17, 1, 200, 1, 4, 1, 0)
    result = native.quotes(packet, 8192, None, [code], market)[code]
    assert result["latest"] is None
    assert result["reference_price"] == (None if reference is None else "1.165")
    assert result["volume"] == (None if volume is None else "0")
    row[10] = "invalid"
    with pytest.raises(ValueError):
        native.quotes(packet, 8192, None, [code], market)
    table["rows"] = []
    with pytest.raises(ValueError):
        native.quotes(packet, 8192, None, [code], market)
