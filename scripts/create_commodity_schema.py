"""Explicit offline additive maintenance for the two commodity tables."""

import argparse
import asyncio
import hashlib
from copy import deepcopy

from create_fx_schema import run

from empire.features.commodity.contract import PRICE, TABLES
from empire.plugins.infra.schema_manifest import manifest, shape, validate_shapes


def price_digest(conn):
    digest = hashlib.sha256()
    count = 0
    rows = conn.exec_driver_sql(
        "SELECT unified_code,trade_date,open,high,low,close,volume,amount "
        "FROM commodity_daily_price ORDER BY unified_code,trade_date"
    )
    for row in rows:
        digest.update(repr(tuple(row)).encode("ascii"))
        count += 1
    return count, digest.hexdigest()


def upgrade_prices(conn, exists):
    validate_shapes(conn, [table for table in TABLES if table != PRICE and exists[table]])
    if not exists[PRICE]:
        return {"changed": False}
    expected = manifest()["tables"][PRICE]
    actual = shape(conn, PRICE)
    if actual == expected:
        return {"changed": False}
    original = deepcopy(expected)
    columns = ("open", "high", "low", "close")
    for field in columns:
        original["columns"][field]["nullable"] = False
    if actual != original:
        raise ValueError("商品价格表与可升级版本不符")
    before = price_digest(conn)
    conn.exec_driver_sql(
        "ALTER TABLE commodity_daily_price "
        + ", ".join(f"MODIFY COLUMN `{field}` DECIMAL(28,10) NULL" for field in columns)
    )
    conn.commit()
    validate_shapes(conn, [PRICE])
    if price_digest(conn) != before:
        raise RuntimeError("商品日线升级前后内容不一致")
    return {"changed": True, "rows": before[0], "sha256": before[1]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--report")
    parser.add_argument("--apply", action="store_true")
    asyncio.run(run(parser.parse_args(), TABLES, upgrade_existing=upgrade_prices))
