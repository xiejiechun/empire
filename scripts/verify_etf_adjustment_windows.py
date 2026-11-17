"""Real conversion windows through official collectors, archive, SQL and review."""

import argparse
import asyncio
import json
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

import httpx
from capacity_session import CapacitySession
from sqlalchemy import text
from verify_etf_adjustments import seed

from empire.bootstrap import build_manager
from empire.core.config import load_config, project_root
from empire.core.redaction import redact
from empire.features.market_review.etf_flows import read_etf_flows
from empire.plugins.infra.redis_store import create_client
from empire.plugins.infra.routing import PROXY_FALLBACK, ROUTE_COUNTS, USE_PROXY

# Independent source implementation totals, not expectations computed by the
# function under test. SSE old windows round source shares to 100 units.
WINDOWS = [
    ("510500.SH", "2015-04-14", "0.28032483", "2966093841", "831467244"),
    ("510500.SH", "2022-08-26", "1.14539", "5173467244", "5925768617"),
    ("512480.SH", "2021-03-26", "2", "5382501800", "10765003600"),
    ("513500.SH", "2022-03-29", "2", "2560819285", "5121638570"),
    ("512480.SH", "2026-07-02", "2", "8683003600", "17366007200"),
]


async def run(session, config):
    cfg, _, rows = seed(session, config)
    calendar = {r["trade_date"]: bool(r["is_trade"]) for r in rows}
    trades = sorted(d for d, v in calendar.items() if v)
    manager = build_manager(cfg)
    routes = {}
    tokens = [
        v.set(x) for v, x in [(USE_PROXY, True), (PROXY_FALLBACK, True), (ROUTE_COUNTS, routes)]
    ]
    session.report.update(
        feature="etf-adjustment-real-windows",
        window_results=[],
        cash_controls=[],
        ordinary_controls=[],
        routes=routes,
    )
    try:
        for cap in (
            "collector.sse_etf_shares",
            "collector.ttjj_etf_nav",
            "collector.ttjj_etf_adjustments",
        ):
            await manager.start(cap)
        shares = manager.registry.get("collector.sse_etf_shares")
        nav = manager.registry.get("collector.ttjj_etf_nav")
        adjustment = manager.registry.get("collector.ttjj_etf_adjustments")
        query = manager.registry.get("etf.adjustments.query")

        async def collect(c, **kwargs):
            for attempt in range(2):
                try:
                    await c.execute(**kwargs, baseline_revision=await c.checkpoint_revision())
                    return
                except httpx.RequestError:
                    if attempt:
                        raise
                    print("Resuming saved window after transport failure", flush=True)

        async def get_window(code, stamp):
            day = date.fromisoformat(stamp)
            i = trades.index(day)
            dates = trades[i - 2 : i + 3]
            assert len(dates) == 5
            await collect(
                shares, sample_dates=[d.isoformat() for d in dates], end=dates[-1].isoformat()
            )
            await collect(nav, codes=[code], start=dates[0].isoformat(), end=dates[-1].isoformat())
            return dates

        def read_ledger(conn, code, day):
            i = trades.index(day)
            previous = trades[i - 1]
            result = read_etf_flows(conn, day, previous, calendar, cfg["redis"]["namespace"])
            row = next(r for r in result["current"]["details"] if r["code"] == code)
            return row

        for code, stamp, ratio, before, after in WINDOWS:
            print("Reading full conversion window " + code + " " + stamp, flush=True)
            dates = await get_window(code, stamp)
            await collect(
                adjustment, codes=[code], start=stamp[:4] + "-01-01", end=dates[-1].isoformat()
            )
            row = await query.read(lambda conn: read_ledger(conn, code, date.fromisoformat(stamp)))
            if row["reason"]:
                session.report.setdefault("rejected_windows", []).append(dict(code=code, date=stamp, ledger=row))
                raise ValueError(code + " " + stamp + ": " + row["reason"])
            with localcontext() as ctx:
                ctx.prec = 80
                r, a, c = map(Decimal, (ratio, before, after))
                b, q, n = map(
                    Decimal, (row["previous_shares"], row["current_shares"], row["unit_nav"])
                )
                # Independently expressed creation difference in old units,
                # translated to final units using official implementation totals.
                reference = ((a - b) * r + (q - c)) * n
                actual = Decimal(row["amount_yuan"])
                error = abs(actual - reference)
                share_precision_bound = (Decimal(50) * (1 + abs(r))) * n
                assert row["adjusted"] and error <= max(
                    Decimal(10000), abs(reference) * Decimal(".01")
                )
                assert share_precision_bound <= max(Decimal(10000), abs(reference) * Decimal(".01"))
                session.report["window_results"].append(
                    dict(
                        code=code,
                        date=stamp,
                        ledger=row,
                        independent_reference_yuan=str(reference),
                        absolute_error_yuan=str(error),
                        source_100_share_rounding_bound_yuan=str(share_precision_bound),
                        registration_pure_conversion_zero=str((c - (a * r + (c - a * r))) * n),
                        dates=[d.isoformat() for d in dates],
                    )
                )
            for day in dates[1:]:
                ledger = await query.read(lambda conn, d=day: read_ledger(conn, code, d))
                if (
                    not ledger["reason"]
                    and not ledger["events"]
                    and abs(Decimal(ledger["amount_yuan"])) >= 1000000
                ):
                    session.report["ordinary_controls"].append(
                        dict(code=code, date=day.isoformat(), ledger=ledger)
                    )

        # Conversion funds need not pay cash dividends. Use three frozen
        # source-sample securities with actual 2026 distributions instead.
        cash_codes = ["510300.SH", "560510.SH", "560530.SH"]
        await collect(adjustment, codes=cash_codes, start="2026-01-01", end="2026-11-16")

        def cash_dates(conn):
            return [
                tuple(r)
                for r in conn.execute(
                    text(
                        "SELECT unified_code,MAX(effective_date) FROM etf_share_adjustment_event WHERE event_type='cash_dividend' AND unified_code IN ('510300.SH','560510.SH','560530.SH') AND effective_date BETWEEN '2026-01-01' AND '2026-11-16' GROUP BY unified_code ORDER BY unified_code LIMIT 3"
                    )
                )
            ]

        for code, day in await query.read(cash_dates):
            print("Reading cash dividend control " + code + " " + day.isoformat(), flush=True)
            await get_window(code, day.isoformat())
            row = await query.read(lambda conn: read_ledger(conn, code, day))
            assert not row["reason"] and not row["adjusted"], row
            assert row["baseline_shares"] == row["previous_shares"], row
            session.report["cash_controls"].append(
                dict(code=code, date=day.isoformat(), ledger=row)
            )
        assert len(session.report["window_results"]) == 5
        assert (
            len(session.report["cash_controls"]) == 3
            and len(session.report["ordinary_controls"]) >= 3
        )
        results = session.report["window_results"]
        absolute_reference = sum(abs(Decimal(r["independent_reference_yuan"])) for r in results)
        absolute_error = sum(Decimal(r["absolute_error_yuan"]) for r in results)
        assert absolute_error <= (
            absolute_reference * Decimal(".01") if absolute_reference >= 1000000 else Decimal(10000)
        )
        pending = await manager.registry.get("redis.store").client.xlen(
            manager.registry.get("redis.store").stream
        )
        assert pending == 0
        session.report.update(
            pending=pending,
            absolute_reference_yuan=str(absolute_reference),
            absolute_error_yuan=str(absolute_error),
            unsupported="159919 2019深市旧窗口403仅解析；真实同日多事件/红利再投未取得，模拟边界另验。现金到账误差未验。",
        )
    finally:
        records = manager.registry.optional("collection.records")
        if records:
            session.report["source_errors"] = {}
            session.report["source_error_details"] = []
            for project in ("sse-etf-shares", "ttjj-etf-nav", "ttjj-etf-adjustments"):
                errors = await records.list_error_summaries(project, limit=100)
                session.report["source_errors"][project] = errors
                for item in errors["rows"]:
                    detail = await records.get_error(project, item["id"])
                    selected = {k: detail.get(k) for k in ("id", "request_url", "metadata", "body_sha256", "observed_bytes")}
                    try:
                        raw = json.loads(detail.get("body", ""))
                        selected["page_metadata"] = {k: raw.get(k) for k in ("ErrCode", "TotalCount", "PageIndex", "PageSize", "pageHelp") if k in raw}
                        if isinstance(selected["page_metadata"].get("pageHelp"), dict):
                            selected["page_metadata"]["pageHelp"].pop("data", None)
                    except (ValueError, TypeError):
                        pass
                    session.report["source_error_details"].append(selected)
        await manager.shutdown()
        for v, t in zip((USE_PROXY, PROXY_FALLBACK, ROUTE_COUNTS), tokens):
            v.reset(t)
        redis = create_client(cfg["redis"])
        try:
            keys = [k async for k in redis.scan_iter(match=cfg["redis"]["namespace"] + ":*")]
            if keys:
                await redis.delete(*keys)
        finally:
            await redis.aclose()


def main(args):
    root = project_root()
    cfg = load_config(args.config)
    paths = [
        p.relative_to(root).as_posix()
        for p in (root / "src/empire/features/etf_fundamentals").glob("*.py")
    ]
    paths += [
        "scripts/verify_etf_adjustment_windows.py",
        "scripts/verify_etf_adjustments.py",
        "scripts/capacity_session.py",
        "src/empire/features/market_review/etf_flows.py",
    ]
    with CapacitySession(
        cfg["mysql"],
        json.loads(Path(args.test_mysql).read_text("utf8")),
        root=root,
        subject="indices",
        output=args.output,
        input_paths=paths,
    ) as session:
        session.report["bindings"] = session.frozen_inputs
        asyncio.run(run(session, cfg))
        session.measurements_complete = True
    print("PASS real conversion windows and independent references")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config")
    p.add_argument("--test-mysql", required=True)
    p.add_argument("--output", required=True)
    args = p.parse_args()
    try:
        main(args)
    except Exception as exc:
        raise SystemExit(redact(exc, load_config(args.config))) from None
