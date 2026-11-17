import argparse
import importlib
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import inspect

from empire.core.config import load_config
from empire.features.etf_fundamentals.adjustment_contract import TABLES
from empire.plugins.infra.mysql_store import make_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("EMPIRE_INTEGRATION") != "1", reason="Private SQL opt-in"
    ),
]


@pytest.fixture
def maintenance(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    module = importlib.import_module("create_etf_fundamentals_schema")
    cfg = load_config()
    lock = Mock()
    redis = AsyncMock()
    redis.xlen.return_value = 0
    monkeypatch.setattr(module, "load_config", lambda _path: cfg)
    monkeypatch.setattr(module, "acquire_instance_lock", lambda: lock)
    monkeypatch.setattr(module, "create_client", lambda _settings: redis)
    return module, cfg, lock, redis


async def test_explicit_adjustment_tables_preserve_existing_business_and_are_repeatable(
    maintenance, tmp_path
):
    module, cfg, lock, redis = maintenance
    engine = make_engine(cfg["mysql"])
    try:
        with engine.begin() as conn:
            for table in TABLES:
                conn.exec_driver_sql(f"DROP TABLE `{table}`")
            conn.exec_driver_sql(
                "INSERT INTO trade_calendar(trade_date,is_trade,updated_at) "
                "VALUES('2026-11-13',1,NOW())"
            )
        args = argparse.Namespace(config=None, apply=True, report=str(tmp_path / "schema.json"))
        await module.run(args, TABLES)
        report = json.loads(Path(args.report).read_text("utf-8"))
        assert report["applied"] and report["unchanged_existing_business"]
        assert set(report["tables"]) == set(TABLES)
        assert not any(report["exists"].values())
        assert report["before"] == report["after"]
        with engine.connect() as conn:
            assert set(TABLES) <= set(inspect(conn).get_table_names())
        await module.run(args, TABLES)
        repeated = json.loads(Path(args.report).read_text("utf-8"))
        assert all(repeated["exists"].values())
        assert repeated["before"] == report["after"] == repeated["after"]
        assert lock.unlock.call_count == 2
        assert redis.aclose.await_count == 2
    finally:
        engine.dispose()


async def test_pending_archive_rejects_adjustment_ddl_and_releases_resources(maintenance, tmp_path):
    module, cfg, lock, redis = maintenance
    engine = make_engine(cfg["mysql"])
    try:
        with engine.begin() as conn:
            for table in TABLES:
                conn.exec_driver_sql(f"DROP TABLE `{table}`")
        redis.xlen.return_value = 1
        args = argparse.Namespace(config=None, apply=True, report=str(tmp_path / "schema.json"))
        with pytest.raises(RuntimeError, match="待归档消息未清零"):
            await module.run(args, TABLES)
        with engine.connect() as conn:
            assert not set(TABLES) & set(inspect(conn).get_table_names())
        assert not Path(args.report).exists()
        lock.unlock.assert_called_once()
        redis.aclose.assert_awaited_once()
    finally:
        engine.dispose()
