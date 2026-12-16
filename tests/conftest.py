"""Keep existing transport/archival fixtures focused on a single dividend period."""
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest


@pytest.fixture(autouse=True)
def require_integration_isolation(request):
    # A mixed explicit file list can collect an integration module without
    # loading its directory's conftest. Fail before any test body can run.
    if (os.environ.get("EMPIRE_INTEGRATION") == "1"
            and request.node.path.parent == Path(__file__).parent / "integration"
            and request.node.path.stem != "test_state_unit_isolated"
            and "private_business_database" not in request.fixturenames):
        pytest.fail("Missing private_business_database. Run integration tests together in a separate invocation.")


@pytest.fixture(autouse=True)
def bounded_dividend_period_fixture(request, monkeypatch):
    if request.module.__name__.split('.')[-1] in {
        'test_capital_lifecycle', 'test_capital_recovery', 'test_capital_archive',
    }:
        monkeypatch.setattr('empire.features.capital_actions.dividend_history.report_periods',
                            AsyncMock(return_value=['2025-12-31']))
