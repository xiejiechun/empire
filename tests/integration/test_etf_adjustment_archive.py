import asyncio
import copy
import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import event, text

from empire.contracts.data import make_envelope
from empire.contracts.download import FilePolicy
from empire.features.etf_fundamentals import adjustment_dataset as mapping
from empire.features.etf_fundamentals.adjustment_pdf import MAX_FILE
from empire.features.etf_fundamentals.adjustment_read import interval_context, read_context
from empire.features.etf_fundamentals.collector import unpack_cursor
from empire.plugins.infra.download_storage import DownloadStorage
from empire.plugins.infra.response_reader import ManagedResponse
from tests.etf_pdf_fixture import pdf_bytes
from tests.integration.test_etf_fundamentals_archive import pipeline, pytestmark  # noqa: F401
from tests.prefetch_source import prefetch_http
from tests.test_etf_adjustment_source import (
    BODY,
    CODE,
    NOTICE,
    VALUATION,
    discovery_html,
    index_raw,
)


@pytest.fixture
async def adjusted(pipeline, tmp_path):  # noqa: F811
    manager, _, redis = pipeline
    await manager.start("collector.ttjj_etf_adjustments")
    q = manager.registry.get("etf.adjustments.query")
    q.directory.catalog = AsyncMock(
        return_value=[dict(code=CODE, name="ETF", native_market="USHJ")]
    )
    c = manager.registry.get("collector.ttjj_etf_adjustments")
    basis = {
        **NOTICE,
        "notice_id": "AN202103301478558773",
        "title": "ETF基金合同",
        "announced_date": "2021-03-30",
    }

    storage = DownloadStorage(tmp_path / "pdfs", quota_bytes=2 * MAX_FILE, min_free_bytes=0)

    def fetch(method, url, **kw):
        p = kw["params"]
        if "fhsp_" in url:
            raw = discovery_html([["2022年", "2022-08-26", "份额拆分", "1:1.1454"]])
        elif "JJGG" in url:
            raw = index_raw([basis] if p["type"] == 1 else [NOTICE], category=p["type"])
        else:
            assert isinstance(kw["policy"], FilePolicy) and "pdf.dfcfw.com/pdf/H2_" in url
            raw = pdf_bytes(VALUATION if basis["notice_id"] in url else BODY)
            sink = storage.begin(kw["policy"])
            try:
                sink.write(raw)
                artifact = sink.commit()
            finally:
                storage.end(sink)
            return ManagedResponse(httpx.Response(200, request=httpx.Request(method, url)), b"", artifact=artifact)
        return httpx.Response(200, content=raw)

    c.http = prefetch_http(request=AsyncMock(side_effect=fetch))
    return manager, c, q, redis


async def collect(c):
    return await asyncio.wait_for(
        c.execute(
            codes=[CODE],
            start="2022-01-01",
            end="2022-12-31",
            baseline_revision=await c.checkpoint_revision(),
        ),
        20,
    )


async def test_formal_source_to_sql_preview_proof_hot_cold_and_old(adjusted):
    manager, c, q, redis = adjusted
    await collect(c)
    assert await redis.client.xlen(redis.stream) == 0
    rows = (await q.browse())["rows"]
    assert str(rows[0]["ratio_new"]) == "1.145390000000000000"
    detail = await q.detail(rows[0]["record_key"])
    assert detail["evidence_excerpt"] and detail["pre_shares"] == 5173467244
    evidence = await q.read(
        lambda conn: interval_context(
            read_context(conn, date(2022, 8, 25), date(2022, 8, 26)),
            CODE,
            date(2022, 8, 25),
            date(2022, 8, 26),
        )
    )
    assert evidence["ready"] and evidence["basis"]["currency"] == "CNY"
    assert evidence["events"][0]["ratio_new"] == "1.14539"
    assert all(
        e.status == "pass"
        for e in await q.check(dict(start="2022-01-01", end="2022-12-31"))
        if e.blocking
    )
    dml = []

    def track(conn, cursor, sql, params, context, many):
        if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) and any(
            t in sql for t in mapping.TABLES
        ):
            dml.append(sql)

    for engine in (q.mysql.engine, q.mysql.archive_engine):
        event.listen(engine, "before_cursor_execute", track)
    archive = manager.registry.get("archive.worker")
    try:
        await collect(c)
        assert not dml
        await archive.fingerprints.invalidate(mapping.FINGERPRINT_NAMESPACE, "ttjj")
        await collect(c)
        assert not dml
        p, _ = await c.fetch_unit(
            dict(code=CODE, start="2022-01-01", through="2022-12-31"), reservation=None
        )
        p["events"][0]["post_shares"] = "5925768618"
        e = envelope(c, p)
        await archive._archive_data(e, mapping.normalize(e))
        assert dml and (await q.browse())["rows"][0]["post_shares"] == 5925768618
        dml.clear()
        stale = e.model_copy(update=dict(observed_at=datetime.now(UTC) - timedelta(days=1)))
        stale.raw_payload["events"][0]["post_shares"] = "5925768619"
        await archive.fingerprints.invalidate(mapping.FINGERPRINT_NAMESPACE, "ttjj")
        await archive._archive_data(stale, mapping.normalize(stale))
        assert not dml and (await q.browse())["rows"][0]["post_shares"] == 5925768618
    finally:
        for engine in (q.mysql.engine, q.mysql.archive_engine):
            event.remove(engine, "before_cursor_execute", track)


def envelope(c, payload, **changes):
    return make_envelope(
        source="ttjj",
        dataset=c.dataset,
        business_key=CODE + ":2022",
        job_key=c.job_key,
        batch_id="revision",
        run_id="revision",
        payload=copy.deepcopy(payload),
    ).model_copy(update=changes)


async def test_same_count_replacement_withdrawal_and_corrupt_proof(adjusted):
    manager, c, q, redis = adjusted
    await collect(c)
    archive = manager.registry.get("archive.worker")
    p, _ = await c.fetch_unit(
        dict(code=CODE, start="2022-01-01", through="2022-12-31"), reservation=None
    )
    p["events"][0]["event_key"] = "replaced-key"
    e = envelope(c, p)
    await archive._archive_data(e, mapping.normalize(e))
    assert [r["event_key"] for r in (await q.browse())["rows"]] == ["replaced-key"]
    with q.mysql.engine.begin() as conn:
        conn.execute(text("UPDATE etf_share_adjustment_event SET post_shares=post_shares+1"))
    assert (
        next(
            e
            for e in await q.check(dict(start="2022-01-01", end="2022-12-31"))
            if e.criterion == "keys"
        ).status
        == "fail"
    )
    p["events"] = []
    p["basis"] = []
    e = envelope(c, p)
    await archive._archive_data(e, mapping.normalize(e))
    assert (await q.browse())["rows"] == [] and (await q.browse(kind="basis"))["rows"] == []
    assert await redis.client.xlen(redis.stream) == 0


async def test_sql_failure_post_commit_replay_and_clean_queue(adjusted, monkeypatch):
    manager, c, q, redis = adjusted
    archive = manager.registry.get("archive.worker")
    await archive.stop()
    archive.stop_event.clear()
    task = asyncio.create_task(collect(c))
    async with asyncio.timeout(5):
        while await redis.client.xlen(redis.stream) != 1:
            await asyncio.sleep(0.02)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    original = mapping.write

    def fail(*args):
        original(*args)
        raise RuntimeError("transaction failure")

    monkeypatch.setattr(mapping, "write", fail)
    with pytest.raises(RuntimeError, match="transaction failure"):
        await archive.flush()
    assert (await q.browse())["rows"] == [] and await redis.client.xlen(redis.stream) == 1
    monkeypatch.setattr(mapping, "write", original)
    put = archive.fingerprints.put
    monkeypatch.setattr(
        archive.fingerprints, "put", AsyncMock(side_effect=RuntimeError("post commit"))
    )
    with pytest.raises(RuntimeError, match="post commit"):
        await archive.flush()
    assert len((await q.browse())["rows"]) == 1 and await redis.client.xlen(redis.stream) == 1
    monkeypatch.setattr(archive.fingerprints, "put", put)
    await archive.flush()
    assert await redis.client.xlen(redis.stream) == 0


async def test_source_failure_does_not_publish_checkpoint(adjusted):
    _, c, _, redis = adjusted
    original = c.http.request

    async def truncated(method, url, **kwargs):
        response = await original(method, url, **kwargs)
        if "JJGG" in url:
            d = json.loads(response.content)
            d["TotalCount"] = 101
            return httpx.Response(200, content=json.dumps(d).encode())
        return response

    c.http.request = truncated
    with pytest.raises(ValueError, match="截断"):
        await collect(c)
    assert not unpack_cursor((await c.ingest.checkpoint(c.job_key))["cursor"])
    assert await redis.client.xlen(redis.stream) == 0


async def test_delayed_archive_allows_later_unit_and_resume_without_redownload(adjusted):
    manager, c, q, redis = adjusted
    archive = manager.registry.get("archive.worker")
    await archive.stop()
    archive.stop_event.clear()
    units = [
        dict(code=CODE, start=f"{year}-01-01", through=f"{year}-12-31") for year in (2022, 2021)
    ]
    c.query.plan = AsyncMock(return_value=units)
    kwargs = dict(codes=[CODE], start="2021-01-01", end="2022-12-31")
    task = asyncio.create_task(c.execute(**kwargs))
    async with asyncio.timeout(5):
        while await redis.client.xlen(redis.stream) != 2:
            await asyncio.sleep(0.02)
    checkpoint = unpack_cursor((await c.ingest.checkpoint(c.job_key))["cursor"])
    assert checkpoint["phase"] == "awaiting_archive" and checkpoint["index"] == 2
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    c.http.request = AsyncMock(
        side_effect=AssertionError("resume must not download published units")
    )
    await archive.flush()
    # The coordinator serializes one project; the stopped scanner needs the
    # next explicit flush to service its second disjoint annual message.
    await archive.flush()
    await asyncio.wait_for(c.execute(**kwargs), 5)
    assert await redis.client.xlen(redis.stream) == 0
    assert unpack_cursor((await c.ingest.checkpoint(c.job_key))["cursor"])["phase"] == "complete"


async def test_document_cache_requires_current_month_and_content_bound_proof(adjusted):
    from empire.plugins.infra.collection_state_unit import unit_path

    manager, c, q, redis = adjusted
    await collect(c)
    assert (await q.documents(CODE, 2022))["basis"]
    archive = manager.registry.get("archive.worker")
    cache = archive.fingerprints
    identity = CODE + ":2022"
    # Simulate last month's unchanged SQL observation; a current, matching
    # archive cache can establish this month's no-DML confirmation.
    with q.mysql.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE collection_state SET payload=JSON_SET(payload,:path,:old) WHERE namespace=:ns AND project_id=:p"
            ),
            dict(
                path=unit_path(CODE) + '.years."2022".observed',
                old="2000-01-01T00:00:00+00:00",
                ns=q.namespace,
                p=c.project_id,
            ),
        )
    assert (await q.documents(CODE, 2022))["basis"]
    hash_key, expiry_key = cache.keys(mapping.FINGERPRINT_NAMESPACE, "ttjj")
    original = await redis.client.hget(hash_key, identity)
    await redis.client.zadd(expiry_key, {identity: 1})
    assert await q.documents(CODE, 2022) == dict(basis={}, events={})
    now = int((await redis.client.time())[0])
    await redis.client.zadd(expiry_key, {identity: now + cache.ttl})
    await redis.client.hset(hash_key, identity, "{broken")
    assert await q.documents(CODE, 2022) == dict(basis={}, events={})
    await redis.client.hset(hash_key, identity, original)
    assert (await q.documents(CODE, 2022))["basis"]
    with q.mysql.engine.begin() as conn:
        conn.execute(text("UPDATE etf_share_adjustment_event SET post_shares=post_shares+1"))
    assert await q.documents(CODE, 2022) == dict(basis={}, events={})


async def test_known_result_with_unknown_snapshot_only_excludes_its_interval(adjusted, monkeypatch):
    from empire.features.etf_fundamentals import adjustment_source as source
    from empire.features.etf_fundamentals.adjustment_math import adjusted_flow

    _, c, q, redis = adjusted
    original = source.implemented

    def unknown_snapshot(body, code, notice, discovered):
        return original(body.replace("510500", "159246"), "159246.SZ", notice, discovered)

    monkeypatch.setattr(source, "implemented", unknown_snapshot)
    await collect(c)
    assert await redis.client.xlen(redis.stream) == 0
    context = await q.read(lambda conn: read_context(conn, date(2022, 8, 25), date(2022, 8, 29)))
    during = interval_context(context, CODE, date(2022, 8, 25), date(2022, 8, 26))
    after = interval_context(context, CODE, date(2022, 8, 26), date(2022, 8, 29))
    assert during["ready"] and after["ready"] and after["events"] == []
    assert during["events"][0]["snapshot_basis"] == "unknown"
    with pytest.raises(ValueError, match="快照边界"):
        adjusted_flow("5173467244", "5925768617", "1", during["events"])
    assert (await q.documents(CODE, 2022))["events"][NOTICE["notice_id"]]["status"] == "unconfirmed"
    # A content-bound result is reused this month without dropping its limits.
    monkeypatch.setattr(source, "implemented", lambda *a: pytest.fail("cached result should be reused"))
    await collect(c)
    assert await redis.client.xlen(redis.stream) == 0
