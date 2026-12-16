"""Verify local documentation links, operational contracts, and stable evidence."""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from urllib.parse import unquote

EXPECTED_TABLES = {
    'yuanhang_level1_day', 'us_ai_minute_day',
    'etf_daily_share', 'etf_share_day', 'etf_daily_nav', 'etf_nav_year',
    'etf_valuation_basis', 'etf_share_adjustment_event', 'etf_share_event_year',
    'fx_daily_price', 'fx_price_year', 'commodity_daily_price', 'commodity_price_year', 'world_index_daily_price', 'world_index_price_year', 'repo_daily_price', 'repo_price_year', 'us_ai_daily_price', 'us_ai_price_year', 'pbc_buyout_tender', 'fx678_calendar_event', 'fx678_calendar_week',
    "graymarket_day", "graymarket_daily",
    'industry_margin_day', 'industry_margin_daily',
    'market_margin_series', 'market_margin_daily',
    'margin_security', 'margin_daily',
    'yuanhang_daily_price', 'yuanhang_price_year', 'yuanhang_corporate_action',
    'yuanhang_capital', 'yuanhang_series_proof',
    'yuanhang_limit_pool', 'yuanhang_limit_member', 'yuanhang_limit_reason',
    'theme_daily', 'theme_detail', 'theme_category', 'theme_stock', 'theme_stock_reason',

    "hot_list_day", "hot_list_reason", "hot_list_seat",
    'capital_funding', 'capital_project', 'capital_transaction', 'capital_equity_summary',
    'capital_equity_position', 'capital_ipo', 'capital_encumbrance', 'capital_release',
    'restricted_share_unlock', 'restricted_share_unlock_detail', 'restricted_share_unlock_industry',
    'holder_report', 'holder_member',
    'earnings_forecast', 'earnings_quick', 'earnings_disclosure', 'earnings_report', 'shareholder_count', 'shareholder_change',
    'stock_repurchase_plan',
    'trading_rule_value', 'trading_rule_citation',
    'security_code_alias',
    'security_listing_event',
    'stock_listing',
    'security_name_change', 'security_st_event',
    'industry', 'industry_member', 'yuanhang_index', 'ths_index_member_state', 'ths_index_member',
    'yuanhang_index_daily_price', 'yuanhang_index_price_year',
    'yuanhang_etf', 'yuanhang_etf_daily_price', 'yuanhang_etf_price_year',
    "stock", "finance_news", "trade_calendar", "suspension_event", "suspension_source_date", "income_statement", "balance_statement", "cashflow_statement",
    "collection_state", "app_setting", "dividend_plan", "additional_issue", "rights_issue",
}
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")


def documentation_files(root: Path) -> list[Path]:
    values = [root / "README.md", root / "AGENTS.md"]
    for folder in ("docs", "deploy", "sql/changes"):
        values.extend((root / folder).rglob("*.md"))
    values.extend((root / "src").rglob("*.md"))
    return sorted(set(values))


def _link_target(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("<") and ">" in raw:
        return raw[1:raw.index(">")]
    return raw.split(maxsplit=1)[0]


def broken_links(root: Path) -> list[str]:
    errors: list[str] = []
    for document in documentation_files(root):
        text = document.read_text(encoding="utf-8")
        fence = None
        for number, line in enumerate(text.splitlines(), 1):
            marker = re.match(r'^\s{0,3}(`{3,}|~{3,})', line)
            if marker:
                if fence is None:
                    fence = marker[1]
                elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                    fence = None
                continue
            if fence is not None:
                continue
            # Literal SQL CHECK regexes and key examples are not Markdown links.
            link_text = re.sub(r'(`+).*?\1', 'CODE', line)
            for matched in LINK_RE.finditer(link_text):
                target = unquote(_link_target(matched.group(1)))
                if target.startswith(("http://", "https://", "mailto:", "codex://", "help:", "#")):
                    continue
                if re.match(r"^[A-Za-z]:[/\\]", target) or target.startswith(("/", "\\\\")):
                    errors.append(f"{document.relative_to(root)}:{number}: absolute link {target}")
                    continue
                path_text, _, fragment = target.partition("#")
                resolved = (document.parent / path_text).resolve()
                try:
                    resolved.relative_to(root.resolve())
                except ValueError:
                    errors.append(f"{document.relative_to(root)}:{number}: link escapes repository {target}")
                    continue
                if not resolved.exists():
                    errors.append(f"{document.relative_to(root)}:{number}: missing link {target}")
                    continue
                line_match = re.fullmatch(r"L(\d+)", fragment)
                if line_match and resolved.is_file():
                    line_count = len(resolved.read_text(encoding="utf-8", errors="replace").splitlines())
                    if int(line_match.group(1)) > line_count:
                        errors.append(f"{document.relative_to(root)}:{number}: line anchor outside file {target}")
    return errors


def schema_tables(root: Path) -> set[str]:
    schema = (root / "sql/schema.sql").read_text(encoding="utf-8")
    return set(re.findall(r"^CREATE TABLE IF NOT EXISTS\s+(\w+)", schema, re.MULTILINE))


def _assert_evidence(root: Path) -> None:
    path = root / "docs/evidence/release-baseline-2026-09-27.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    if set(value) != {"schema_version", "recorded_at_utc", "source", "gate", "artifacts",
                      "portable_distribution", "scope_limitations"}:
        raise RuntimeError("Release baseline evidence has an unexpected schema")
    if value["schema_version"] != 1 or not re.fullmatch(r"[0-9a-f]{40}", value["source"]["commit"]):
        raise RuntimeError("Release baseline source identity is invalid")
    for key in ("requirements_sha256", "dependency_report_sha256", "executable_sha256"):
        if not HASH_RE.fullmatch(value["artifacts"][key]):
            raise RuntimeError(f"Release baseline {key} is invalid")
    if value["gate"]["tests_passed"] <= 0 or value["gate"]["tests_skipped"] < 0:
        raise RuntimeError("Release baseline test counts are invalid")
    if not all(value["portable_distribution"].values()):
        raise RuntimeError("Release baseline portable distribution evidence is incomplete")
    serialized = json.dumps(value, ensure_ascii=False).lower()
    for forbidden in ("password", "redis://", "mysql://", "d:\\\\project", "c:\\\\users"):
        if forbidden in serialized:
            raise RuntimeError(f"Release baseline contains forbidden machine or credential data: {forbidden}")


def verify(root: Path) -> dict[str, int]:
    links = broken_links(root)
    if links:
        raise RuntimeError("Documentation links are invalid:\n" + "\n".join(links))
    tables = schema_tables(root)
    if tables != EXPECTED_TABLES:
        raise RuntimeError(f"Schema table contract changed: {sorted(tables)}")
    services = (root / "deploy/windows-services.md").read_text(encoding="utf-8")
    for table in sorted(tables):
        if f"`{table}`" not in services:
            raise RuntimeError(f"Windows service guide omits SQL table: {table}")
    if "网站覆盖设置会丢失" in services or "不会随 Redis 重启丢失" not in services:
        raise RuntimeError("Windows service guide contradicts MySQL configuration persistence")
    example = tomllib.loads((root / "config/app.example.toml").read_text(encoding="utf-8"))
    ingest = example["ingest"]
    required_capacity = (
        f"{ingest['max_queue_entries']:,}", f"{int(ingest['high_watermark'] * 100)}%",
        f"{int(ingest['low_watermark'] * 100)}%", f"{ingest['max_page_bytes'] // 1024} KiB",
    )
    if any(item not in services for item in required_capacity):
        raise RuntimeError("Windows service capacity text differs from app.example.toml")
    for document in documentation_files(root):
        for number, line in enumerate(document.read_text(encoding="utf-8").splitlines(), 1):
            if "config/local.toml" in line and not any(mark in line for mark in ("旧", "当时")):
                raise RuntimeError(
                    f"{document.relative_to(root)}:{number}: legacy config path is presented as current"
                )
    if __package__:
        from .documentation_contract import verify_review
    else:
        from documentation_contract import verify_review

    verify_review(root)
    _assert_evidence(root)
    return {"documents": len(documentation_files(root)), "links": sum(
        len(LINK_RE.findall(path.read_text(encoding="utf-8")))
        for path in documentation_files(root)
    ), "schema_tables": len(tables)}


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parents[1]
    result = verify(project_root)
    print("PASS documentation contracts: " + ", ".join(
        f"{key}={value}" for key, value in result.items()
    ))
