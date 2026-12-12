from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from empire.features.etf_fundamentals.collector import Collector, pack_cursor, unpack_cursor
from empire.features.etf_fundamentals.contract import CONTRACT, digest
from tests.prefetch_source import prefetch_http


@pytest.mark.parametrize("project", ["sse-etf-shares", "szse-etf-shares", "ttjj-etf-nav"])
async def test_complete_round_publishes_all_before_any_archive_wait(project):
    c = Collector(project)
    units = (
        [dict(code="510300.SH", start="2025-12-31", through="2026-01-01")]
        if c.source == "ttjj"
        else [dict(date="2026-11-12"), dict(date="2026-11-13")]
    )
    state = dict(revision=0, cursor={})
    pending, published = [], []
    c.http = prefetch_http()
    c.query = SimpleNamespace(plan=AsyncMock(return_value=dict(units=units, recent=[])))
    c.records = SimpleNamespace(sanitize_text=str, error=AsyncMock())

    async def publish(envelopes, **kw):
        assert not c.confirmation.page_status.await_count
        pending.extend(envelopes)
        published.extend(envelopes)
        state.update(revision=state["revision"] + 1, cursor=kw["cursor"])
        return dict(state)

    c.ingest = SimpleNamespace(
        checkpoint=AsyncMock(side_effect=lambda job: dict(state)),
        publish_page=AsyncMock(side_effect=publish),
        capacity=AsyncMock(return_value=dict(available=True)),
        advance_checkpoint=AsyncMock(),
    )

    async def read(unit, **kw):
        return [], datetime.now(UTC)

    c.fetch_unit = read

    async def confirm(*args):
        assert len(published) == 2
        pending.clear()
        return dict(status="complete", page=2)

    c.confirmation = SimpleNamespace(page_status=AsyncMock(side_effect=confirm))
    # Exercise the actual publication helper; capacity behavior is unrelated here.
    from empire.features.etf_fundamentals import collector

    async def send(ingest, stats, envelopes, **kw):
        return await publish(envelopes, **kw)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(collector, "publish_with_capacity", send)
        result = await c.execute()
    assert result["phase"] == "complete" and not pending
    assert c.ingest.advance_checkpoint.await_count == 1
    assert c.http.buffer_budget.used == 0


@pytest.mark.parametrize("project", ["sse-etf-shares", "szse-etf-shares"])
async def test_recent_absence_keeps_gap_and_archives_other_days_then_replans(project):
    from empire.contracts.collector import CollectionSourceGap
    from empire.features.etf_fundamentals import collector

    c = Collector(project)
    c.http = prefetch_http()
    units = [dict(date="2026-11-17"), dict(date="2005-01-28")]
    c.query = SimpleNamespace(plan=AsyncMock(return_value=dict(units=units, recent=["2026-11-17"])))
    state, published = dict(revision=0, cursor={}), []

    async def advance(**kw):
        state.update(revision=state["revision"] + 1, cursor=kw["cursor"])
        return dict(state)

    async def publish(ingest, stats, messages, **kw):
        assert not c.confirmation.page_status.await_count
        published.extend(messages)
        return await advance(**kw)

    c.ingest = SimpleNamespace(checkpoint=AsyncMock(side_effect=lambda _: dict(state)),
        advance_checkpoint=AsyncMock(side_effect=advance))
    c.records = SimpleNamespace(sanitize_text=str, add_error=AsyncMock())
    c.fetch_unit = AsyncMock(return_value=([], datetime.now(UTC)))

    async def confirm(*args):
        assert [m.raw_payload["date"] for m in published] == ["2005-01-28"]
        return dict(status="complete")

    c.confirmation = SimpleNamespace(page_status=AsyncMock(side_effect=confirm))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(collector, "publish_with_capacity", publish)
        with pytest.raises(CollectionSourceGap, match="2026-11-17"):
            await c.execute()
        cursor = unpack_cursor(state["cursor"])
        assert cursor["phase"] == "source_gap" and cursor["pending_dates"] == ["2026-11-17"]
        assert cursor["index"] == 2 and cursor["pages"] == 1
        assert c.stats["status"] == "source_gap" and c.stats["source_gap_units"] == 1
        c.records.add_error.assert_not_awaited()
        c.confirmation.page_status.assert_awaited_once()
        assert c.http.buffer_budget.used == 0
        # On the next round a gap has no SQL proof, so it remains eligible.
        c.query.plan.return_value = dict(units=[], recent=[])
        result = await c.execute(baseline_revision=state["revision"])
    assert result["phase"] == "complete" and c.query.plan.await_count == 2
    assert c.stats["source_gap_units"] == 0


async def test_invalid_source_is_still_error_and_does_not_advance():
    c = Collector("sse-etf-shares")
    c.http = prefetch_http()
    c.query = SimpleNamespace(plan=AsyncMock(return_value=dict(
        units=[dict(date="2026-11-17")], recent=["2026-11-17"])))
    c.ingest = SimpleNamespace(checkpoint=AsyncMock(return_value=dict(revision=0, cursor={})),
        advance_checkpoint=AsyncMock())
    c.records = SimpleNamespace(sanitize_text=str, add_error=AsyncMock())
    c.fetch_unit = AsyncMock(side_effect=ValueError("invalid fields"))
    with pytest.raises(ValueError, match="invalid fields"):
        await c.execute()
    c.ingest.advance_checkpoint.assert_not_awaited()
    c.records.add_error.assert_awaited_once()
    assert c.stats["status"] == "error" and c.http.buffer_budget.used == 0


async def test_fresh_resumes_unconfirmed_batch_before_replanning():
    c = Collector("sse-etf-shares")
    cursor = dict(
        contract=CONTRACT,
        scope=digest(dict(codes=None, start=None, end=None, sample_dates=None)),
        phase="awaiting_archive",
        batch="interrupted",
        units=[dict(date="2026-11-13")],
        recent=[],
        index=1,
        pages=1,
        collected=1,
    )
    c.ingest = SimpleNamespace(
        checkpoint=AsyncMock(return_value=dict(revision=7, cursor=pack_cursor(cursor))),
        advance_checkpoint=AsyncMock(),
    )
    c.query = SimpleNamespace(plan=AsyncMock())
    c.confirmation = SimpleNamespace(
        page_status=AsyncMock(return_value=dict(status="complete", page=1))
    )
    c.records = SimpleNamespace(sanitize_text=str, error=AsyncMock())
    result = await c.execute(fresh=True, baseline_revision=7)
    assert result["batch"] == "interrupted" and result["phase"] == "complete"
    c.query.plan.assert_not_awaited()
    c.confirmation.page_status.assert_awaited_once()
    c.ingest.advance_checkpoint.assert_awaited_once()


def test_full_catalog_plan_fits_shared_checkpoint_and_roundtrips():
    import json

    units = [dict(code=f"{i:06d}.SH", start="2026-11-03", through="2026-11-16") for i in range(5000)]
    cursor = dict(units=units, index=0, pages=0, phase="fetch")
    packed = pack_cursor(cursor)
    assert len(json.dumps(packed).encode()) < 16384
    assert unpack_cursor(packed) == cursor
    with pytest.raises(ValueError):
        unpack_cursor({**packed, "units": packed["units"] + "junk"})


async def test_years_publish_individually_and_resume_only_unfinished_years():
    import asyncio

    c = Collector("ttjj-etf-nav")
    c.http = prefetch_http()
    c.query = SimpleNamespace(plan=AsyncMock(return_value=dict(
        units=[dict(code="510300.SH", start="2004-12-30", through="2026-11-13")], recent=[])))
    state, messages, requests = dict(revision=0, cursor={}), [], []

    async def publish(envelopes, **kw):
        assert len(envelopes) == 1
        assert not c.confirmation.page_status.await_count
        if len(messages) == 1 and len(requests) == 1:
            raise asyncio.CancelledError
        messages.extend(envelopes)
        state.update(revision=state["revision"] + 1, cursor=kw["cursor"])
        return dict(state)

    async def fetch(unit, **kw):
        requests.append(unit)
        return [], datetime.now(UTC)

    c.fetch_unit = fetch
    c.ingest = SimpleNamespace(checkpoint=AsyncMock(side_effect=lambda _: dict(state)),
        publish_page=AsyncMock(side_effect=publish), advance_checkpoint=AsyncMock())
    c.confirmation = SimpleNamespace(page_status=AsyncMock(return_value=dict(status="complete")))
    c.records = SimpleNamespace(sanitize_text=str, add_error=AsyncMock())
    from empire.features.etf_fundamentals import collector

    async def send(ingest, stats, envelopes, **kw):
        return await publish(envelopes, **kw)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(collector, "publish_with_capacity", send)
        with pytest.raises(asyncio.CancelledError):
            await c.execute()
        partial = unpack_cursor(state["cursor"])
        assert partial["index"] == 0 and partial["next_year"] == 2005 and partial["pages"] == 1
        result = await c.execute()
    assert requests[1]["start"] == "2005-01-01"
    assert result["phase"] == "complete" and result["pages"] == 23
    assert [m.raw_payload["start"][:4] for m in messages] == [str(y) for y in range(2004, 2027)]
    c.query.plan.assert_awaited_once()
    c.confirmation.page_status.assert_awaited_once()


async def test_only_recent_gap_finishes_without_empty_message_or_archive_wait():
    from empire.contracts.collector import CollectionSourceGap
    c = Collector("szse-etf-shares")
    c.http = prefetch_http()
    c.query = SimpleNamespace(plan=AsyncMock(return_value=dict(
        units=[dict(date="2026-11-17")], recent=["2026-11-17"])))
    state = dict(revision=0, cursor={})

    async def advance(**kw):
        state.update(revision=state["revision"] + 1, cursor=kw["cursor"])
        return dict(state)

    c.ingest = SimpleNamespace(checkpoint=AsyncMock(side_effect=lambda _: dict(state)),
        advance_checkpoint=AsyncMock(side_effect=advance), publish_page=AsyncMock())
    c.confirmation = SimpleNamespace(page_status=AsyncMock())
    c.records = SimpleNamespace(sanitize_text=str, add_error=AsyncMock())
    c.fetch_unit = AsyncMock(return_value=([], datetime.now(UTC)))
    with pytest.raises(CollectionSourceGap):
        await c.execute()
    assert unpack_cursor(state["cursor"])["pending_dates"] == ["2026-11-17"]
    c.ingest.publish_page.assert_not_awaited()
    c.confirmation.page_status.assert_not_awaited()
    c.records.add_error.assert_not_awaited()
    assert c.http.buffer_budget.used == 0
