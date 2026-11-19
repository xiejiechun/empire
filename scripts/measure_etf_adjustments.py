"""Measure typed ETF evidence storage, formal writes and bounded review reads."""

import argparse
import asyncio
import copy
import json
import time
import tracemalloc
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from capacity_session import CapacitySession
from create_name_change_schema import ddl
from schema_evidence_scope import objects
from sqlalchemy import text

from empire.contracts.data import make_envelope
from empire.core.config import load_config, project_root
from empire.features.etf_fundamentals import adjustment_dataset as mapping
from empire.features.etf_fundamentals.adjustment_contract import PROJECT, TABLES
from empire.features.etf_fundamentals.adjustment_query import AdjustmentQuery
from empire.features.etf_fundamentals.adjustment_read import interval_context, read_context
from empire.features.etf_fundamentals.collector import pack_cursor, unpack_cursor
from empire.plugins.infra.collection_state_unit import read_unit, save_unit


def payload(code):
    first = date(2026, 1, 1)
    evidence = dict(
        notice_id="AN202601010000000000",
        announced_date="2026-01-01",
        evidence_url="http://pdf.dfcfw.com/pdf/H2_AN202601010000000000_1.pdf",
        evidence_excerpt="容量样本：人民币每份净值和实施证据",
        document_hash="a" * 64,
    )
    basis = []
    for i in range(20):
        left = first + timedelta(days=15 * i)
        basis.append(
            dict(
                valid_from=left.isoformat(),
                valid_to=(left + timedelta(days=14)).isoformat() if i < 19 else None,
                currency="CNY",
                nav_basis_shares="1",
                **evidence,
            )
        )
    events = []
    for i in range(4):
        day = (first + timedelta(days=30 * i)).isoformat()
        events.append(
            dict(
                event_key="split:" + day,
                effective_date=day,
                record_date=None,
                event_type="split",
                status="implemented",
                ratio_new="2",
                ratio_old="1",
                pre_shares="1000000000",
                post_shares="2000000000",
                rounding_rule="exact",
                snapshot_basis="confirmed",
                sequence=0,
                **evidence,
            )
        )
    return dict(
        page=1,
        code=code,
        start="2026-01-01",
        through="2026-12-31",
        basis=basis,
        events=events,
        index_hash="b" * 64,
        index_count=4,
        unresolved_count=0,
    )


def main(args):
    root = project_root()
    paths = [
        p.relative_to(root).as_posix()
        for p in (root / "src/empire/features/etf_fundamentals").glob("*.py")
    ]
    paths += ["scripts/measure_etf_adjustments.py", "scripts/capacity_session.py"]
    paths += ['src/empire/sources/'+name+'.py' for name in ('pdf_text', 'pdf_download', 'fund_announcements')]
    with CapacitySession(
        load_config(args.config)["mysql"],
        json.loads(Path(args.test_mysql).read_text("utf8")),
        root=root,
        subject="indices",
        output=args.output,
        input_paths=paths,
    ) as session:
        with session.engine.begin() as conn:
            for table in (*TABLES, "collection_state"):
                conn.exec_driver_sql(ddl(table))
        observed = datetime.now(UTC)

        def archive(p, stamp=observed):
            envelope = make_envelope(
                source="ttjj",
                dataset="etf.adjustment.range",
                business_key=p["code"] + ":2026",
                job_key=PROJECT + "-v1",
                batch_id="capacity",
                run_id="capacity",
                payload=p,
            ).model_copy(update=dict(observed_at=stamp))
            data = mapping.normalize(envelope)
            with session.engine.begin() as conn:
                previous, exists = read_unit(conn, "capacity", PROJECT, "ttjj", p["code"])
                result = mapping.write(conn, envelope, {**data, "archive_state": previous})
                updated = mapping.archive_state(envelope, data, result, previous)
                save_unit(
                    conn,
                    "capacity",
                    PROJECT,
                    "ttjj",
                    mapping.FINGERPRINT_NAMESPACE,
                    p["code"],
                    updated,
                    previous,
                    exists,
                )
            return result

        started = time.perf_counter()
        for i in range(5000):
            archive(payload(f"{i:06}.SH"))
            if i % 1000 == 999:
                print(f"Archived capacity units {i + 1}/5000", flush=True)
        imported = time.perf_counter() - started
        p = payload("000000.SH")
        repeat = archive(p)
        changed = copy.deepcopy(p)
        changed["events"][0]["evidence_excerpt"] += "修订"
        revised = archive(changed, observed + timedelta(seconds=1))
        assert repeat["written_count"] == 0 and revised["written_count"] > 0
        for p in (p, changed):
            assert mapping.normalize(
                SimpleNamespace(raw_payload=p, source="ttjj", business_key=p["code"] + ":2026")
            )

        async def dispatch(callback):
            return callback()

        q = AdjustmentQuery("capacity")
        q.mysql = SimpleNamespace(read_engine=session.engine, read=dispatch)

        async def measure():
            result, details = {}, {}
            for label, callback in (
                ("list", lambda: q.browse(start="2026-01-01", end="2026-12-31")),
                ("detail", lambda: q.detail("000001.SH|split:2026-01-01")),
            ):
                times = []
                for _ in range(21):
                    start = time.perf_counter()
                    data = await callback()
                    times.append((time.perf_counter() - start) * 1000)
                    assert data
                result[label + "_p95_ms"] = sorted(times[1:])[18]
                details[label] = dict(
                    first_ms=times[0],
                    warm_ms=times[1:],
                    encoded_bytes=len(json.dumps(data, default=str, ensure_ascii=False).encode()),
                )
            times = []
            tracemalloc.start()
            for _ in range(6):
                start = time.perf_counter()
                context = await q.read(
                    lambda conn: read_context(conn, date(2026, 11, 13), date(2026, 11, 16))
                )
                assert len(context["proven"]) == 5000
                assert all(
                    interval_context(context, f"{i:06}.SH", date(2026, 11, 13), date(2026, 11, 16))[
                        "ready"
                    ]
                    for i in range(5000)
                )
                times.append((time.perf_counter() - start) * 1000)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            result["review_traced_p95_ms"] = max(times[1:])
            result["review_python_peak_bytes"] = peak
            details["review"] = dict(
                first_ms=times[0],
                warm_ms=times[1:],
                heads=5000,
                events=20000,
                applicable_basis=5000,
                retained_normalized_bytes=sum(
                    len(str(r).encode()) for items in context["events"].values() for r in items
                ),
            )
            return result, details

        measurements, queries = asyncio.run(measure())
        units = [
            dict(code=f"{i:06}.SH", start="2026-01-01", through="2026-11-16") for i in range(5000)
        ]
        cursor = dict(
            contract=1,
            scope="c" * 64,
            phase="fetch",
            batch="d" * 32,
            units=units,
            index=0,
            pages=0,
            collected=0,
        )
        packed = pack_cursor(cursor)
        assert unpack_cursor(packed) == cursor
        long_units = [
            dict(code=f"{i:06}.SH", start=f"{year}-01-01", through=f"{year}-12-31")
            for i in range(64)
            for year in range(2005, 2027)
        ]
        assert unpack_cursor(pack_cursor({**cursor, "units": long_units}))["units"] == long_units
        with session.engine.connect() as conn:
            conn.exec_driver_sql("ANALYZE TABLE " + ",".join(TABLES))
            allocation = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT TABLE_NAME AS table_name,TABLE_ROWS AS estimated_rows,DATA_LENGTH AS data_length,INDEX_LENGTH AS index_length FROM information_schema.tables WHERE table_schema=:db"
                    ),
                    dict(db=session.database),
                ).mappings()
                if r["table_name"] in TABLES
            ]
            explain = {
                k: [dict(r) for r in conn.exec_driver_sql("EXPLAIN " + sql).mappings()]
                for k, sql in dict(
                    security="SELECT * FROM etf_share_adjustment_event WHERE unified_code='000001.SH' AND effective_date BETWEEN '2026-01-01' AND '2026-12-31' ORDER BY effective_date,event_key LIMIT 500",
                    day="SELECT unified_code,event_key FROM etf_share_adjustment_event WHERE effective_date='2026-01-01' ORDER BY unified_code,event_key LIMIT 200",
                    basis="SELECT unified_code,valid_from,currency FROM etf_valuation_basis WHERE valid_from<='2026-11-16' AND (valid_to IS NULL OR valid_to>='2026-11-13') ORDER BY unified_code,valid_from LIMIT 10001",
                ).items()
            }
        measurements.update(
            import_seconds=imported,
            allocated_bytes=sum(r["data_length"] + r["index_length"] for r in allocation),
            cursor_bytes=len(json.dumps(packed).encode()),
        )
        limits = dict(
            list_p95_ms=250,
            detail_p95_ms=150,
            review_traced_p95_ms=10000,
            review_python_peak_bytes=160 * 1024**2,
            import_seconds=300,
            allocated_bytes=512 * 1024**2,
            cursor_bytes=16384,
        )
        scopes = objects(
            (root / "sql/schema.sql").read_text("utf8"),
            json.loads((root / "sql/schema-contract.json").read_text("utf8")),
            json.loads((root / "sql/business-schema.json").read_text("utf8")),
            TABLES,
        )
        session.report.update(
            bindings=session.frozen_inputs,
            feature="etf-adjustments",
            schema_objects=scopes,
            ddl_scopes={k: v["ddl_sha256"] for k, v in scopes.items()},
            measurements=measurements,
            limits=limits,
            queries=queries,
            allocation=allocation,
            explain=explain,
            conditions=dict(
                sample="5000证券×20计价区间=100000依据；20000事件和5000年度头；模拟放大非实采",
                cache="首次单列，20热列表/详情、5热复盘；不清buffer pool",
                memory="tracemalloc复盘，不是进程RSS；SQL写入走正式normalize/write/state",
            ),
            correctness=dict(
                repeat_business_dml=repeat["written_count"],
                revision_business_dml=revised["written_count"],
                cursor_5000_roundtrip=True,
                cursor_64_by_22_years_roundtrip=True,
            ),
            message_bytes=dict(maximum=len(json.dumps(p, ensure_ascii=False).encode())),
            reviewed_tradeoffs="计价区间关闭旧版，证据摘录只详情；5000证券年度正文读至2万条上限，超限明确失败。压力池是人为放大，30年15万头、20万事件容量仅可按单表实际分配外推，未测全历史冷盘。",
        )
        if any(measurements[k] > v for k, v in limits.items()):
            raise ValueError("ETF adjustment capacity exceeds declared limits")
        session.measurements_complete = True
    print("PASS ETF adjustment capacity " + args.output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--test-mysql", required=True)
    parser.add_argument("--output", required=True)
    main(parser.parse_args())
