"""Task-owned preview declarations: only existing formal read services are exposed."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class View:
    id: str
    title: str
    capability: str
    method: str
    mode: str = "cursor"
    fixed: dict = field(default_factory=dict)
    filters: tuple = ("code", "start", "end")
    hidden: bool = False
    parent: str = ""


def _views(task):
    if task == 'ths-yuanhang-level1-daily':
        return [View('records', '证券日五档回放', 'yuanhang.level1.query', 'browse')]
    if task == 'ths-yuanhang-level1-live':
        return [View('latest', '五档最新采样', 'yuanhang.level1.latest', 'browse', filters=('code',))]
    if task == "fx678-calendar":
        return [View(kind, title, "fx678_calendar.query", "browse",
                     fixed={"category":kind}, filters=("start","end"))
                for kind,title in (("data","财经数据"),("event","财经大事"),("holiday","假期预告"))]
    if task == "pbc-buyout-tenders":
        return [View("records", "买断式逆回购招标公告", "pbc_buyout.query", "browse", filters=("start", "end"))]
    if task == 'ths-us-ai-minutes':
        return [View('minutes', '美股历史分时', 'us_ai.minutes.query', 'browse')]
    if task == 'ths-us-ai-daily':
        return [View('records','美股AI核心股历史日K','us_ai.daily.query','browse')]
    if task == 'ths-repo-daily':
        return [View('records','逆回购历史日K','repo_market.daily.query','browse')]
    if task == 'ths-us-ai-live':
        return [View('latest','美股AI核心股最新行情','us_ai.latest.query','browse',mode='snapshot',filters=('code',)),
                View('minutes', '美东当日分时', 'us_ai.latest.query', 'intraday', mode='snapshot', filters=('code',))]
    if task == 'ths-repo-live':
        return [View('latest','逆回购最新行情','repo_market.latest.query','browse',mode='snapshot',filters=('code',))]
    if task == 'ths-world-index-daily':
        return [View('records','指数历史日K','world_index.daily.query','browse')]
    if task == 'ths-world-index-live':
        return [View('latest','指数最新行情','world_index.latest.query','browse',mode='snapshot',filters=('code',))]
    if task == 'ths-commodity-daily':
        return [View('records','商品历史日K','commodity.daily.query','browse')]
    if task == 'ths-commodity-live':
        return [View('latest','商品最新行情','commodity.latest.query','browse',mode='snapshot',filters=('code',))]
    if task == 'ttjj-etf-adjustments':
        return [View(kind, title, 'etf.adjustments.query', 'browse', fixed={'kind': kind})
                for kind, title in (('events', '折算与分红'), ('basis', '计价依据'), ('coverage', '事件覆盖'))]

    if task in ('sse-etf-shares', 'szse-etf-shares', 'ttjj-etf-nav'):
        return [View('records', '历史净值明细' if task == 'ttjj-etf-nav' else '每日总份额',
                     'etf.fundamentals.query', 'browse', fixed={'source': task.split('-')[0]})]
    if task == 'ths-yuanhang-etfs':
        return [View('etfs', 'ETF目录', 'yuanhang.etfs.query', 'browse', filters=('code', 'search'))]
    if task == 'ths-yuanhang-etf-prices':
        return [View('records', '已归档ETF日K', 'yuanhang.etf.prices.query', 'browse')]
    if task == 'ths-yuanhang-etf-latest':
        return [View('latest', 'Redis最新行情', 'yuanhang.etf.latest.query', 'browse', filters=('code', 'search'))]
    if task == "ths-fx-live":
        return [View("latest", "最新行情", "fx.latest.query", "browse", filters=("code",))]
    if task == "ths-fx-daily":
        return [View("records", "历史日K线", "fx.daily.query", "browse")]

    if task == "eastmoney-graymarket-live":
        return [View("live", "盘中资金榜", "graymarket.query", "browse_live", "live",
                     fixed={"pool": "graymarket"}, filters=("day", "code"))]
    if task == "eastmoney-graymarket":
        return [View("records", "已归档日榜", "graymarket.query", "browse")]
    if task == "ths-market-margin":
        return [View("records", "已归档数据", "market_margin.query", "browse", filters=("search", "start", "end"))]
    if task == "tdx-industry-margin":
        return [View("records", "已归档数据", "industry_margin.query", "browse", filters=("search", "start", "end"))]
    simple = {
        "tdx-margin": ("margin.query", "browse"),
        "tdx-hot-list": ("hot_list.query", "browse"),
        "ths-listings": ("listings.query", "list_records"),
        "tdx-listing-status": ("listing_status.query", "list_events"),
        "tdx-unlocks": ("unlocks.tdx_query", "list_records"),
        "tdx-unlock-industries": ("unlock_industries.tdx_query", "list_records"),
        "eastmoney-repurchases": ("repurchases.query", "list_plans"),
        **{
            f"tdx-{k.replace('_', '-')}": (f"{k}.tdx_query", "list_records")
            for k in (
                "earnings_forecast",
                "earnings_quick",
                "earnings_disclosure",
                "earnings_report",
                "holder_count",
                "shareholder_changes",
            )
        },
        "tdx-company-renames": ("names.company.query", "list_events"),
        "tdx-security-renames": ("names.security.query", "list_events"),
        "tdx-st-implementation": ("st.implementation.query", "list_events"),
        "tdx-st-removal": ("st.removal.query", "list_events"),
        "ths-yuanhang-index-prices": ("index.prices.query", "browse"),
    }
    if task in simple:
        cap, method = simple[task]
        return [
            View(
                "records",
                "已归档数据",
                cap,
                method,
                filters=("industry", "start", "end")
                if task == "tdx-unlock-industries"
                else ("code", "start", "end"),
            )
        ]
    if task.startswith("rules-"):
        return [
            View(
                "rules",
                "规则数据",
                "rules." + task[6:].replace("-", "_") + ".query",
                "list_rules",
                filters=("market",),
            )
        ]
    if task in ("ths-stocks", "sina-stocks"):
        return [
            View(
                "stocks",
                "当前统一股票列表",
                "stocks.query",
                "list_stocks",
                "offset",
                filters=("search", "market"),
            )
        ]
    if task == "sina-news":
        return [
            View(
                "news",
                "财经快讯",
                "news.query",
                "list_news",
                "news",
                filters=("search", "start", "end", "important"),
            )
        ]
    if task == "cninfo-calendar":
        return [
            View("calendar", "交易日历", "calendar.query", "month", "month", filters=("month",))
        ]
    if task == "ths-industries":
        return [
            View(
                "members",
                "行业与成分",
                "industries.query",
                "list_members",
                "offset",
                filters=("search", "industry"),
            )
        ]
    if task == "ths-yuanhang-indices":
        return [View('indices', 'A股指数', 'yuanhang.indices.query', 'browse', filters=('search', 'selected_index')),
                View('members', '对应成分', 'indices.query', 'browse', fixed={'mode': 'members'},
                     filters=('selected_index',), hidden=True, parent='indices')]
    if task == "ths-yuanhang-index-members":
        return [
            View(mode, title, "indices.query", "browse", fixed={"mode": mode}, filters=("search", "selected_index"))
            for mode, title in [("indices", "指数目录"), ("members", "指数成分")]
        ]
    if task == "ths-holders":
        return [
            View(k, title, k + ".query", "browse")
            for k, title in [
                ("top_holders", "前十大股东"),
                ("float_holders", "前十大流通股东"),
                ("bond_holders", "债券持有人"),
            ]
        ]
    if task == "ths-capital":
        from empire.features.ths_capital.contract import SECTIONS, TABLE_SECTIONS

        return [
            View(
                table + ":" + section,
                SECTIONS[section]
                + " · "
                + {
                    "capital_funding": "资金",
                    "capital_project": "项目",
                    "capital_transaction": "交易",
                    "capital_equity_summary": "汇总",
                    "capital_equity_position": "持仓",
                    "capital_ipo": "参股",
                    "capital_encumbrance": "原事件",
                    "capital_release": "解除记录",
                }[table],
                "ths_capital.query",
                "browse",
                fixed=dict(table=table, section=section),
            )
            for table, sections in TABLE_SECTIONS.items()
            for section in sections
        ]
    for kind in ("income", "balance", "cashflow"):
        if task == "ths-" + kind:
            return [
                View(
                    kind,
                    "报告期数据",
                    kind + ".query",
                    "list_statements",
                    "list",
                    filters=("code",),
                )
            ]
    if task == "tdx-suspensions":
        return [View("events", "停复牌事件", "suspensions.query", "list_events", "offset", filters=("code", "market", "start", "end"))]
    for kind in ("dividends", "additional_issues", "rights_issues"):
        if task == "tdx-" + kind.replace("_", "-"):
            return [View(kind, "事件与方案", kind + ".query", "list_events", "list")]
    if task in ("kaipanla-themes", "kaipanla-theme-details"):
        return [
            View("daily", "题材日目录", "themes.query", "daily", "day", filters=("day",)),
            View(
                "details",
                "题材详情与关联证券",
                "themes.query",
                "detail_page",
                "theme",
                filters=("theme_id",),
            ),
        ]
    if task == "ths-yuanhang-prices":
        return [
            View(
                "prices",
                "不复权日行情",
                "yuanhang.history.query",
                "prices",
                "security",
                filters=("security", "start", "end"),
            )
        ]
    if task == "ths-yuanhang-financial":
        return [
            View(
                "actions",
                "权息事件",
                "yuanhang.history.query",
                "actions",
                "security",
                filters=("security", "start", "end"),
            ),
            *[
                View(
                    k,
                    t,
                    "yuanhang.history.query",
                    "capital_points",
                    "security",
                    fixed={"kind": k},
                    filters=("security", "start", "end"),
                )
                for k, t in [
                    ("total", "总股本"),
                    ("circulating", "流通股本"),
                    ("free_float", "自由流通股本"),
                ]
            ],
        ]
    if task.startswith("ths-yuanhang-"):
        pool = task.removeprefix("ths-yuanhang-").removesuffix("-live").replace("-", "_")
        if pool == "reason":
            return [
                View(
                    "reason",
                    "涨停原因",
                    "yuanhang.limits.query",
                    "reason",
                    "reason",
                    filters=("security", "day"),
                )
            ]
        if not task.endswith("-live"):
            return [View(
                "daily",
                "日终池",
                "yuanhang.limits.query",
                "members",
                "pool",
                fixed={"pool": pool},
                filters=("day",),
            )]
        return [View(
                "live",
                "盘中快照",
                "yuanhang.limits.query",
                "browse",
                "live",
                fixed={"pool": pool},
                filters=("day",),
            ),
        ]
    return []


def views(task):
    """Each drill-down is task-bound and runs only after the user selects a row."""
    entries = _views(task)
    if task == "ths-industries":
        entries.insert(0, View("directory", "行业目录", "industries.query", "directory",
                               "directory", filters=("search",)))
    for entry in tuple(entries):
        method, mode, filters, fixed = "", "detail", (), {}
        if task in ('ths-us-ai-minutes', 'ths-us-ai-live') and entry.id == 'minutes':
            method, mode, filters = 'ticks', 'cursor', ('code', 'day')
        elif task == 'ths-yuanhang-level1-daily':
            method, mode, filters = 'ticks', 'cursor', ('security', 'day')
        elif task == 'ttjj-etf-adjustments':
            method, filters, fixed = 'detail', ('record_key',), {'kind': entry.fixed['kind']}
        elif task == "tdx-hot-list":
            method, filters = "detail", ("security", "day")
        elif task == "ths-holders":
            method, filters = "detail", ("record_key",)
        elif task == "ths-capital":
            method, filters = "detail", ("record_key",)
            fixed = {"table": entry.fixed["table"]}
        elif task.startswith("rules-"):
            method, filters = "citation", ("record_key",)
        elif task == "ths-listings":
            method, filters = "detail", ("security",)
        elif task == "tdx-unlocks":
            method, filters = "details", ("record_key",)
        elif task == "eastmoney-repurchases":
            method, filters = "detail", ("plan_id",)
        elif task in ("ths-income", "ths-balance", "ths-cashflow"):
            method, mode, filters = "statement_history", "history", ("security",)
        if method:
            entries.append(View(entry.id + ":detail", entry.title + "详情", entry.capability,
                                method, mode, fixed, filters, True, entry.id))
    return entries
