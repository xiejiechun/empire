"""Bounded real ETF source units through isolated Redis, SQL and official queries."""

import argparse
import asyncio
import copy
import hashlib
import json
import math
import random
from contextvars import ContextVar
from datetime import date
from pathlib import Path

import httpx
from capacity_session import CapacitySession
from sqlalchemy import text

from empire.bootstrap import build_manager
from empire.core.config import load_config, project_root
from empire.core.redaction import redact
from empire.features.etf_fundamentals import adjustment_source
from empire.features.etf_fundamentals.adjustment_contract import BASIS_FIELDS, EVENT_FIELDS, PROJECT
from empire.features.etf_fundamentals.adjustment_dataset import record_values
from empire.features.etf_fundamentals.adjustment_read import interval_context, read_context
from empire.features.etf_fundamentals.contract import digest
from empire.plugins.infra.mysql_store import initialize_database
from empire.plugins.infra.redis_store import create_client
from empire.plugins.infra.routing import PROXY_FALLBACK, ROUTE_COUNTS, USE_PROXY
from empire.sources.html import Document

FIXED = ["510300.SH", "510500.SH", "512480.SH", "513500.SH", "159919.SZ", "511880.SH", "511990.SH"]
SEED = 20261117


def seed(session, config):
    cfg = copy.deepcopy(config)
    cfg["mysql"], cfg["redis"]["namespace"] = session.settings, "empire:test:" + session.run_id
    initialize_database(cfg["mysql"])
    with session.source_engine.connect() as conn:
        session.require_source(conn)
        conn.exec_driver_sql("START TRANSACTION READ ONLY")
        catalog = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT unified_code AS code,name,native_market FROM yuanhang_etf WHERE active=TRUE ORDER BY unified_code LIMIT 5001"
                )
            ).mappings()
        ]
        calendar = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT trade_date,is_trade,updated_at FROM trade_calendar ORDER BY trade_date LIMIT 54901"
                )
            ).mappings()
        ]
        settings = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT kind,setting_key,payload FROM app_setting WHERE namespace=:ns AND kind IN ('site','download') ORDER BY kind,setting_key LIMIT 50"
                ),
                dict(ns=config["redis"]["namespace"]),
            ).mappings()
        ]
        conn.rollback()
    if not 1 <= len(catalog) <= 5000 or not set(FIXED) <= {r["code"] for r in catalog}:
        raise ValueError("ETF实采目录或固定反例无效")
    with session.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO trade_calendar(trade_date,is_trade,updated_at) VALUES(:trade_date,:is_trade,:updated_at)"
            ),
            calendar,
        )
        conn.execute(
            text(
                "INSERT INTO yuanhang_etf(unified_code,name,native_market,active) VALUES(:code,:name,:native_market,TRUE)"
            ),
            catalog,
        )
        conn.execute(
            text(
                "INSERT INTO collection_state(namespace,project_id,source,dataset,payload,updated_at) VALUES(:ns,'ths-yuanhang-etfs','ths_yuanhang','yuanhang.etf.catalog',:payload,NOW())"
            ),
            dict(
                ns=cfg["redis"]["namespace"],
                payload=json.dumps(dict(catalog_hash=digest(catalog), count=len(catalog))),
            ),
        )
        for item in settings:
            conn.execute(
                text(
                    "INSERT INTO app_setting(namespace,kind,setting_key,payload) VALUES(:ns,:kind,:setting_key,:payload)"
                ),
                dict(ns=cfg["redis"]["namespace"], **item),
            )
    return cfg, catalog, calendar


async def collect(session, config, end, explicit_codes=None, require_ready=False):
    cfg, catalog, calendar = seed(session, config)
    codes = [r["code"] for r in catalog]
    sample = sorted(explicit_codes) if explicit_codes else sorted(
        FIXED
        + random.Random(SEED).sample(
            sorted(set(codes) - set(FIXED)), math.ceil(len(codes) * 0.05) - len(FIXED)
        )
    )
    if not sample or len(sample) != len(set(sample)) or not set(sample) <= set(codes):
        raise ValueError("ETF实采显式证券集合无效")
    if explicit_codes and len(sample) > 64:
        raise ValueError("ETF显式反例验收最多64个完整证券")
    session.report.update(
        feature="etf-adjustments",
        seed=SEED,
        catalog_count=len(codes),
        catalog_hash=digest(catalog),
        sample=sample,
        sample_fraction=len(sample) / len(codes),
        sample_scope="explicit-gap-regressions" if explicit_codes else "catalog-five-percent",
        through=end,
        normalized_units=[],
    )
    manager, routes = build_manager(cfg), {}
    tokens = USE_PROXY.set(True), PROXY_FALLBACK.set(True), ROUTE_COUNTS.set(routes)
    try:
        await manager.start("collector.ttjj_etf_adjustments")
        collector = manager.registry.get("collector.ttjj_etf_adjustments")
        query = manager.registry.get("etf.adjustments.query")
        original = collector.fetch_unit
        original_read, original_body = collector.read, collector.body
        diagnostic = ContextVar("etf_source_diagnostic")
        session.report["source_diagnostics"] = []
        proofs = {}

        async def trace_read(url, params, parser, reservation):
            def parse(raw):
                value = parser(raw)
                if "fhsp_" in url:
                    root = Document(raw.decode("utf8")).root
                    diagnostic.get().update(
                        discovered=copy.deepcopy(value),
                        discovery_title=[n.text() for n in root.find("title")],
                        discovery_sha256=hashlib.sha256(raw).hexdigest(),
                    )
                return value

            return await original_read(url, params, parse, reservation)

        async def trace_body(code, notice, reservation):
            body = await original_body(code, notice, reservation)
            trace = diagnostic.get()
            trace["documents"].append(dict(
                notice_id=notice["notice_id"], document_hash=digest(body),
                parsed=[adjustment_source.implemented(body, code, notice, found)
                        for found in trace.get("discovered", [])
                        if found["event_type"] == "split" and "结果" in notice["title"]],
            ))
            return body

        collector.read, collector.body = trace_read, trace_body

        async def capture(unit, *, reservation):
            print(f"Reading complete unit {unit['code']} {unit['start']}", flush=True)
            trace = dict(**unit, documents=[])
            session.report["source_diagnostics"].append(trace)
            token = diagnostic.set(trace)
            try:
                payload, observed = await original(unit, reservation=reservation)
            except Exception as exc:
                print(f"Source unit failure {unit['code']}: {redact(exc, cfg)}", flush=True)
                raise
            finally:
                diagnostic.reset(token)
            proofs[(payload["code"], payload["start"][:4])] = copy.deepcopy(payload)
            return payload, observed

        collector.fetch_unit = capture
        # Eight complete securities per execution also bounds the amount of
        # speculative contract text discarded on a transport failure.
        for offset in range(0, len(sample), 8):
            for attempt in range(2):
                try:
                    await collector.execute(
                        codes=sample[offset : offset + 8],
                        start=end[:4] + "-01-01",
                        end=end,
                        baseline_revision=await collector.checkpoint_revision(),
                    )
                    break
                except (httpx.RequestError, TimeoutError):
                    if attempt:
                        raise
                    print(
                        "Resuming the same saved source scope after transport failure", flush=True
                    )
            print(f"Archived source units {min(offset + 8, len(sample))}/{len(sample)}", flush=True)

        # Keep the frozen 88 unchanged; add complete production PDF
        # counterexamples rather than replacing any frozen sample.
        if not explicit_codes:
            await collector.execute(
                codes=["159008.SZ", "159707.SZ", "589490.SH"], start=end[:4] + "-01-01", end=end,
                baseline_revision=await collector.checkpoint_revision(),
            )
            session.report["additional_regressions"] = ["159008.SZ", "159707.SZ", "589490.SH"]

        async def audit():
            for (code, year), p in proofs.items():

                def read(conn):
                    rows = (
                        conn.execute(
                            text(
                                "SELECT * FROM etf_share_adjustment_event WHERE unified_code=:code AND YEAR(effective_date)=:year ORDER BY effective_date,event_key"
                            ),
                            dict(code=code, year=int(year)),
                        )
                        .mappings()
                        .all()
                    )
                    basis = (
                        conn.execute(
                            text(
                                "SELECT * FROM etf_valuation_basis WHERE unified_code=:code ORDER BY valid_from"
                            ),
                            dict(code=code),
                        )
                        .mappings()
                        .all()
                    )
                    return [record_values(r, EVENT_FIELDS) for r in rows], [
                        record_values(r, BASIS_FIELDS) for r in basis
                    ]

                events, basis = await query.read(read)
                if events != p["events"] or any(b not in basis for b in p["basis"]):
                    raise ValueError("ETF来源规范内容与正式SQL不一致")
                session.report["normalized_units"].append(
                    dict(
                        code=code,
                        year=year,
                        event_count=len(events),
                        basis_count=len(basis),
                        unresolved_count=p["unresolved_count"],
                        event_hash=digest(events),
                        basis_hash=digest(basis),
                    )
                )

        await audit()
        last = date.fromisoformat(end)
        prior = max(r["trade_date"] for r in calendar if r["is_trade"] and r["trade_date"] < last)
        context = await query.read(lambda conn: read_context(conn, prior, last))
        ready = [
            code
            for code in sample
            if (v := interval_context(context, code, prior, last))["ready"] and v["basis"]
        ]
        redis = manager.registry.get("redis.store")
        pending = await redis.client.xlen(redis.stream)
        if pending:
            raise ValueError("ETF折算实采整轮未清队")
        first_cost = dict(collector.stats)
        # A no-change round checks discovery/indexes, reuses verified documents,
        # and still traverses formal publication and archive confirmation.
        await collector.execute(
            codes=sample[:1],
            start=end[:4] + "-01-01",
            end=end,
            baseline_revision=await collector.checkpoint_revision(),
        )
        session.report.update(
            pending=pending,
            ready_codes=ready,
            ready_fraction=len(ready) / len(sample),
            initialization_last_batch=first_cost,
            no_change=dict(collector.stats),
            routes=routes,
            untested="未抽中证券、历史窗口另验、严格历史版本和外币份额",
        )
        if require_ready and ready != sample:
            raise ValueError("ETF固定用途样本尚未全部具备近期计算依据")
    finally:
        records = manager.registry.optional("collection.records")
        if records:
            session.report["source_errors"] = await records.list_error_summaries(PROJECT, limit=100)
            details = []
            for row in session.report["source_errors"]["rows"]:
                detail = await records.get_error(PROJECT, row["id"])
                details.append(
                    {
                        k: detail.get(k)
                        for k in ("id", "request_url", "metadata", "body_sha256", "observed_bytes")
                    }
                )
            session.report["source_error_details"] = details
        session.report["routes"] = routes
        await manager.shutdown()
        for var, token in zip((USE_PROXY, PROXY_FALLBACK, ROUTE_COUNTS), tokens, strict=True):
            var.reset(token)
        client = create_client(cfg["redis"])
        try:
            keys = [k async for k in client.scan_iter(match=cfg["redis"]["namespace"] + ":*")]
            if keys:
                await client.delete(*keys)
        finally:
            await client.aclose()


def main(args):
    root = project_root()
    paths = [
        p.relative_to(root).as_posix()
        for p in (root / "src/empire/features/etf_fundamentals").glob("adjustment*.py")
        if p.name != "adjustment_presentation.py"
    ]
    paths += [
        "scripts/verify_etf_adjustments.py",
        "scripts/capacity_session.py",
        "src/empire/features/etf_fundamentals/download.py",
        "src/empire/features/etf_fundamentals/collector.py",
        "src/empire/features/etf_fundamentals/contract.py",
    ]
    cfg = load_config(args.config)
    paths += ['src/empire/sources/'+name+'.py' for name in ('pdf_text', 'pdf_download', 'fund_announcements')]
    with CapacitySession(
        cfg["mysql"],
        json.loads(Path(args.test_mysql).read_text("utf8")),
        root=root,
        subject="indices",
        output=args.output,
        input_paths=paths,
    ) as session:
        session.report["bindings"] = session.frozen_inputs
        asyncio.run(collect(session, cfg, args.end, args.codes, args.require_ready))
        session.measurements_complete = True
    print(
        "PASS bounded real adjustment source, content equality and whole-round queue cleanup",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--test-mysql", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--codes", nargs="+", help="Frozen complete regression securities; default remains the catalog 5%% sample")
    parser.add_argument("--require-ready", action="store_true", help="Require every selected security to have recent calculation evidence")
    args = parser.parse_args()
    try:
        main(args)
    except Exception as exc:
        raise SystemExit(redact(exc, load_config(args.config))) from None
