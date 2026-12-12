import asyncio
import copy
import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import event, text

from empire.bootstrap import build_manager
from empire.contracts.data import make_envelope
from empire.core.config import load_config
from empire.features.margin.contract import CONTRACT, DATASET, JOB, pack
from empire.features.margin.dataset import MarginDataset
from empire.features.margin.source import parse
from tests.prefetch_source import prefetch_http
from tests.test_tdx_margin import response

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("EMPIRE_INTEGRATION") != "1", reason="Private SQL/Redis opt-in"
    ),
]


@pytest.fixture
async def pipeline():
    cfg = load_config()
    manager = build_manager(cfg)
    store = None
    try:
        await manager.start("collector.tdx_margin")
        c, q = manager.registry.get("collector.tdx_margin"), manager.registry.get("margin.query")
        store = manager.registry.get("redis.store")
        c.http = prefetch_http(
            request=AsyncMock(side_effect=lambda *a, **kw: httpx.Response(200, json=response()))
        )
        yield manager, c, q, store
    finally:
        await manager.shutdown()
        if store:
            from empire.plugins.infra.redis_store import create_client

            client = create_client(cfg["redis"])
            keys = [k async for k in client.scan_iter(match=cfg["redis"]["namespace"] + ":*")]
            if keys:
                await client.delete(*keys)
            await client.aclose()


async def collect(c):
    return await asyncio.wait_for(
        c.execute(codes=["688256.SH"], baseline_revision=await c.checkpoint_revision()), 30
    )


async def test_formal_roundtrip_duplicate_revision_and_query_boundaries(pipeline):
    manager, c, q, store = pipeline
    await collect(c)
    assert await q.history("688256.SH") == parse(response(), "2026-10-30")
    assert await store.client.xlen(store.stream) == 0
    first = await q.browse(code="688256", limit=1)
    assert first["rows"][0]["financing_repaid"] == 10
    second = await q.browse(code="688256", after=first["next"], limit=1)
    assert second["rows"][0]["first_source_row"] is True
    dml = []

    def track(conn, cursor, statement, parameters, context, executemany):
        if (
            statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
            and "margin_" in statement
        ):
            dml.append(statement)

    event.listen(q.mysql.engine, "before_cursor_execute", track)
    event.listen(q.mysql.archive_engine, "before_cursor_execute", track)
    try:
        await collect(c)
        assert not dml
        archive = manager.registry.get("archive.worker")
        await archive.fingerprints.invalidate(MarginDataset.FINGERPRINT_NAMESPACE, "tdx")
        await collect(c)
        assert not dml
        body = copy.deepcopy(response())
        body["ResultSets"][0]["Content"][0][4] = 201
        c.http.request.side_effect = lambda *a, **kw: httpx.Response(200, json=body)
        await collect(c)
        assert dml
        assert (await q.history("688256.SH"))[0][4] == "201"
        assert await store.client.xlen(store.stream) == 0
        stale = make_envelope(
            source="tdx",
            dataset=DATASET,
            job_key=JOB,
            business_key="688256.SH",
            batch_id="stale",
            run_id="stale",
            schema_version=CONTRACT,
            payload=dict(
                page=1,
                code="688256.SH",
                through="2026-10-28",
                rows=pack(parse(response(), "2026-10-30")),
            ),
        )
        stale = stale.model_copy(update={"observed_at": datetime.now(UTC) - timedelta(days=1)})
        mapping = MarginDataset()
        await archive.fingerprints.invalidate(mapping.FINGERPRINT_NAMESPACE, "tdx")
        assert (await archive._archive_data(stale, mapping.normalize(stale)))["written_count"] == 0
        assert (await q.history("688256.SH"))[0][4] == "201"
    finally:
        event.remove(q.mysql.engine, "before_cursor_execute", track)
        event.remove(q.mysql.archive_engine, "before_cursor_execute", track)


async def test_cold_archive_bounds_existing_observed_state_to_one_security(pipeline):
    manager, c, q, store = pipeline
    await collect(c)
    with q.mysql.engine.begin() as conn:
        observed = {f"{i:06d}.SZ": "2026-01-01T00:00:00.000000+00:00" for i in range(1, 5501)}
        conn.execute(text("UPDATE collection_state SET payload=JSON_SET(payload,'$.observed',CAST(:v AS JSON)) "
                          "WHERE namespace=:ns AND project_id='tdx-margin'"),
                     {"v": json.dumps(observed), "ns": store.prefix})
    archive = manager.registry.get("archive.worker")
    await archive.fingerprints.invalidate(MarginDataset.FINGERPRINT_NAMESPACE, "tdx")
    statements = []

    def capture(conn, cursor, sql, params, context, many):
        if "collection_state" in sql:
            statements.append((sql, params))

    event.listen(q.mysql.archive_engine, "before_cursor_execute", capture)
    try:
        await collect(c)
    finally:
        event.remove(q.mysql.archive_engine, "before_cursor_execute", capture)
    assert any("JSON_EXTRACT" in sql and "FOR UPDATE" in sql for sql, _ in statements)
    assert any("JSON_SET" in sql for sql, _ in statements)
    assert all(len(str(params)) < 2000 for _, params in statements)
    with q.mysql.engine.connect() as conn:
        after = json.loads(conn.execute(text("SELECT payload FROM collection_state WHERE namespace=:ns "
                                             "AND project_id='tdx-margin'"), {"ns": store.prefix}).scalar_one())
    assert after["observed"].pop("688256.SH")
    assert after["observed"] == observed and after["progress"]["status"] == "complete"
    assert await store.client.xlen(store.stream) == 0


async def test_failure_retention_commit_replay_and_same_count_corruption(pipeline, monkeypatch):
    manager, c, q, store = pipeline
    archive = manager.registry.get("archive.worker")
    await archive.stop()
    archive.stop_event.clear()
    task = asyncio.create_task(collect(c))
    async with asyncio.timeout(5):
        while await store.client.xlen(store.stream) != 1:
            await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    mapping = next(
        x.mapping
        for x in manager.registry.get("dataset.catalog").contributions
        if DATASET in x.mapping.DATASETS
    )
    original = mapping.write

    def fail(conn, envelope, data):
        original(conn, envelope, data)
        raise RuntimeError("injected transaction failure")

    monkeypatch.setattr(mapping, "write", fail)
    with pytest.raises(RuntimeError, match="transaction failure"):
        await archive.flush()
    assert not await q.history("688256.SH")
    assert await store.client.xlen(store.stream) == 1
    monkeypatch.setattr(mapping, "write", original)
    put = archive.fingerprints.put

    async def fail_redis(*a, **kw):
        raise RuntimeError("injected post-commit failure")

    monkeypatch.setattr(archive.fingerprints, "put", fail_redis)
    with pytest.raises(RuntimeError, match="post-commit"):
        await archive.flush()
    assert len(await q.history("688256.SH")) == 2
    assert await store.client.xlen(store.stream) == 1
    monkeypatch.setattr(archive.fingerprints, "put", put)
    await archive.flush()
    assert await store.client.xlen(store.stream) == 0
    checks = await q.preparation_check("financing", {"codes": ["688256"], "purpose": "analysis"})
    assert next(e for e in checks if e.criterion == "keys").status == "pass"
    # This owned fixture has stopped the archive and invalidates only its cache.
    await archive.fingerprints.invalidate(mapping.FINGERPRINT_NAMESPACE, "tdx")
    with q.mysql.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE margin_daily SET trade_date='2026-10-26' WHERE unified_code='688256.SH' AND trade_date='2026-10-27'"
            )
        )
    checks = await q.preparation_check("financing", {"codes": ["688256"], "purpose": "analysis"})
    assert next(e for e in checks if e.criterion == "keys").status == "fail"


async def test_recent_page_keeps_older_history_without_comparing_source_total(pipeline):
    manager, c, q, store = pipeline
    body = response()
    rows = [[100, 1000, 10, (datetime(2026, 10, 28) - timedelta(days=i)).strftime("%Y%m%d"),
             200, 20, 5, 1] for i in range(42)]
    limits = []

    def request(*args, **kwargs):
        limit = int(json.loads(kwargs["content"])["Params"][-1])
        limits.append(limit)
        page = rows[:limit]
        body["ResultSets"][0].update(Content=page, Count=len(page))
        body["ResultSets"][2]["Content"] = [[len(rows)]]
        return httpx.Response(200, json=body)

    c.http.request.side_effect = request
    await collect(c)
    before = await q.history("688256.SH")
    rows[1][4] = 202
    rows.insert(0, [100, 1000, 10, "20261029", 203, 20, 5, 1])
    await collect(c)
    await collect(c)
    after = await q.history("688256.SH")
    assert limits == [10000, 30, 30]
    assert len(after) == 43 and after[2][4] == "202" and after[30:] == before[29:]
    assert await store.client.xlen(store.stream) == 0


async def test_interrupted_margin_keeps_pool_until_next_round(pipeline):
    _, c, q, store = pipeline
    old = ["600000.SH", "688256.SH"]
    current = ["000001.SZ", "600000.SH"]
    def initial(*a, **kw):
        return httpx.Response(200, json=response() if json.loads(kw["content"])["Params"][2] == "600000" else {"ErrorCode": -1})
    c.http.request.side_effect = initial
    with pytest.raises(ValueError):
        await c.execute(codes=old)
    before = await c.ingest.checkpoint(JOB)
    assert before["scope_codes"] == old and before["cursor"]["index"] == 1
    c.http.request.reset_mock()
    c.http.request.side_effect = lambda *a, **kw: httpx.Response(200, json=response())
    recovered = await c.execute(codes=current, baseline_revision=before["revision"])
    assert recovered["batch_id"] == before["cursor"]["batch_id"]
    assert [json.loads(call.kwargs["content"])["Params"][2] for call in c.http.request.call_args_list] == ["688256"]
    assert not await store.client.hexists(store.prefix + ":checkpoint:" + JOB, "scope_codes")
    following = await c.execute(codes=current, baseline_revision=await c.checkpoint_revision())
    assert following["batch_id"] != recovered["batch_id"]
    assert await q.history("000001.SZ") and await q.history("688256.SH")
    assert not await store.client.xlen(store.stream)
