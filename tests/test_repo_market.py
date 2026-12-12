from datetime import datetime
from decimal import Decimal

import pytest

from empire.core.time import CHINA
from empire.features.commodity import native
from empire.features.repo_market import contract


def test_repo_scope_cutoff_and_native_identity():
    assert len(contract.PRODUCTS) == 18
    assert contract.identity("204182") == "204182.SH"
    assert contract.identity("131811") == "131811.SZ"
    assert contract.native_identity("131810") == "USZD131810"
    assert contract.cutoff(datetime(2026,11,27,16,29,tzinfo=CHINA)) == "2026-11-26"
    assert contract.cutoff(datetime(2026,11,27,16,30,tzinfo=CHINA)) == "2026-11-27"


def test_native_repo_history_preserves_percentage_and_identity(monkeypatch):
    row = {1: 20261127, 7: Decimal("1.375"), 8: Decimal("1.525"), 9: Decimal("1.3"), 11: Decimal("1.455"), 13: 15, 19: 1500}
    table = dict(extra={5:"USZD131810"},fields=[(k,) for k in row],rows=[row])
    monkeypatch.setattr(native,"decode_response",lambda *a,**kw:[table])
    args = (b"",8192,"131810",20261127,20261127)
    assert native.history(*args,"USZD131810",25000,contract.daily_values)[0][4] == "1.455"
    with pytest.raises(ValueError):
        native.history(*args,"USHD204001",25000,contract.daily_values)
    with pytest.raises(ValueError):
        contract.daily_values([1,1,1,1,-1,0])
