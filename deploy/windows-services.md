# Windows 服务接入

远航版原生历史使用 `yuanhang_daily_price`、`yuanhang_price_year`、`yuanhang_corporate_action`、`yuanhang_capital`、`yuanhang_series_proof` 五张表，分别保存不复权日线、年度完整证明、除权事件、三种股本和联合响应证明。已有部署先正常关闭 Empire、确认待归档为 0，再用 `scripts/create_yuanhang_schema.py --apply --report <新报告路径>` 显式增加；启动不建表。`scripts/initialize_yuanhang_history.py --apply --report <新报告路径>` 冻结当前股票池及已结束交易日，通过固定节点身份和共享代理完成全历史采集，整轮归档后逐证券核对集合与内容；失败保留已有事实和断点，不以请求结束或总条数判断完成。详见[远航版实施说明](../docs/ths-yuanhang-implementation.md)。

题材数据新增`theme_daily`、`theme_detail`、`theme_category`、`theme_stock`、`theme_stock_reason`五张结构化表。现有部署通过`scripts/create_theme_schema.py`先预检，在正常关闭Empire且待归档为0后使用`--apply`显式增加；启动不迁移。日内轨迹保留在纯内存Redis七个自然日，最新详情与每日列表由统一归档器写MySQL。游客材料通过`scripts/import_theme_guest_material.py --stdin`显式导入程序同目录config.toml，当前Windows用户DPAPI保护，发布保留原配置；不得将含材料的真实配置公开分发。

应用直接连接 Windows 可运行的 Redis 兼容服务和 MySQL，或用户已有实例。不使用 Docker Desktop / WSL2，不自动安装、升级或修改数据库服务的全局配置。

## 本次接入

- MySQL：`127.0.0.1:3307`，数据库 `empire`；2026-09-23 已核验 MySQL 8.4.9。
- Redis：`127.0.0.1:6379`，逻辑库 `0`；2026-09-23 已核验 Redis 8.6.3，AOF 与自动快照关闭，内存淘汰策略为 `noeviction`。
- 连接凭据在当前用户 `%LOCALAPPDATA%\Empire\config.toml`，不放入程序目录；复制或发布 `dist/Empire` 不会携带本机密码。
- 本项目 Redis 数据使用 `empire:dev` 前缀；测试使用 `empire:test:<随机标识>`，不扫描或清理其他业务的 key。

服务数据目录独立于应用代码与 `.venv`。用户于 2026-09-23 要求减少写盘：Redis 使用内存模式，配置 `appendonly no`、`save ""`、`loglevel nothing`、`logfile /dev/null`。`dbfilename volatile-no-snapshot.rdb` 指向未生成的新文件，避免下次启动加载旧 dump；已有快照/AOF 不再加载，但没有删除共享数据备份。MySQL_Empire 使用 `skip-log-bin`、`general-log=OFF`、`slow-query-log=OFF`、`log-output=NONE`、`log-error=NUL`、空 `log-error-services`。redo/undo 保留。维护记录见 `sql/changes/2026-09-23-low-write.md`。

故障分类、RPO/RTO 当前边界、MySQL 逻辑备份和严格隔离恢复演练统一见 [故障恢复与隔离演练手册](../docs/recovery-runbook.md)。当前未登记已验证备份；Redis 内存状态不在 MySQL 备份中，服务重启后按业务规则重新采集，不能从统一状态伪造待归档数据或运行记录。

## 只读检查

```powershell
.\.venv\Scripts\python.exe -X utf8 -m empire doctor
```

连接检查验证命令可用性并报告持久化状态，AOF 关闭不再阻止启动。MySQL 插件启动还会检查所需表、字段、幂等主键与 InnoDB 引擎；不自动执行 DDL。

## 首次建表

重要股东持股变动使用 `shareholder_change`；现有库通过 `scripts/create_shareholder_change_schema.py` 显式新增，正常关闭程序、待归档队列为0并核对原业务数量，启动不迁移。完整月份和市场的来源事实结构见[重要股东持股变动](../docs/tdx-shareholder-changes.md)。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m empire init-db
```

这是新空库的显式操作，按 sql/schema.sql 创建十四张业务表（含停复牌来源日期关系表），以及 collection_state 统一归档状态表和 app_setting 配置表。不会创建数据库、删除旧表、修改已有字段或搬运历史记录。旧结构的简化通过针对性 SQL 和变更记录单独处理，`init-db` 不代替该过程。

已有表结构不兼容时，保留实际结构并报错；旧版完整业务库须走 scripts/migrate_business_schema.py 显式升级，不能通过反复初始化覆盖已有表。

## 容量设置

2026-09-23 的一次历史快照中，本机共享 Redis 约使用 52.9 GiB / 64 GiB（82.7%）；该数值不是当前容量，也不能作为换机器后的配置依据。当前示例配置采用：

- 达到全实例内存 70% 时暂停本项目采集，降至 50% 以下后恢复。
- 本项目默认最多保留 100,000 条待归档消息，单页发布最多 512 KiB；整批股票发布还须预留完整剩余批次。
- 换机器时应根据 Redis 与其他业务的实测容量调整，但归档索引容量必须覆盖队列上限。

这些设置只控制本项目采集，不会修改 Redis 全局配置。任何暂停都保留断点和已入队数据。完整列表发布前的规范化分页保留在同一 Redis Stream，队列容量必须容纳完整批次；不能裁剪未归档数据释放容量。

采集与归档记录每项目各保留 100 条，错误每项目保留 300 条且原文样本每条最多 64 KiB，都不写 MySQL。Redis 服务或电脑重启后，待归档数据、断点、next_due、频控许可/冷却及运行记录会丢失；任务、网站频控和下载资源配置保存在 MySQL `app_setting`，不会随 Redis 重启丢失。只重启 Empire 且 Redis 仍运行时可以续跑。

通达信增发送配新增 `dividend_plan`（分红送转）、`additional_issue`（增发）、`rights_issue`（配股）三张独立业务表，仍共用 `collection_state` 每项目一行状态。显式维护入口为 `scripts/migrate_business_schema.py`，应用启动不改表。生命周期、来源口径与操作见 [通达信增发送配](../docs/tdx-capital-actions.md)。

财务报表使用 `income_statement`（利润表）、`balance_statement`（资产负债表）和 `cashflow_statement`（现金流量表）。这些表属于独立财报功能，本次增发详情增量优化不修改这些表，也不执行其数据库维护。


### 同花顺财报存储

`income_statement`、`balance_statement`、`cashflow_statement` 分别保存利润、资产负债和现金流量报表，以 `(unified_code, report_date)` 为主键，当前只支持来源 report 口径。JSON payload 保存规范科目、单位和舍入精度，不保存原始响应。三项目各自使用统一 collection_state；恢复清单包括三张表。运行前显式执行 scripts/migrate_business_schema.py，应用启动不自动建表。

行业业务表：`industry` 保存最新目录，`industry_member` 保存最新成分；统一状态仍为 `collection_state`。新增结构使用 `scripts/migrate_business_schema.py` 显式维护，既有业务不删除，无历史变化记录。

开盘啦七项使用 `stock_market_day` 业务头与各项类型化事实表，按 `(kind, unified_code, trade_date)` 原子归档各项独立证券日；旧 `stock_intraday` 经显式拆分核验后删除。成功原文不保存。旧版完整库通过 `scripts/migrate_business_schema.py migrate` 显式转换，启动不建表。维护前正常关闭 Empire，待归档业务经正式链路排空，前后核对规范内容；旧表保留为恢复副本。现行清单共二十四张表；各项业务仍共用 collection_state 与 app_setting。

## 2026-10 业务结构升级

`suspension_source_date` 保存事件出现的来源日期关系；`suspension_event.source_dates_known` 表达未知与已知。固定来源业务表不再重复保存 source，证券键统一为 unified_code；新闻和项目状态仍保存 source。升级前关闭程序，用 scripts/migrate_business_schema.py 的 migrate / verify 显式转换并核对，正常启动不改表。旧单表新增脚本已退役，新空库使用 init-db。迁移失败保持停机并用同一日志 resume；恢复业务写入后不直接回滚旧副本。

现行基础表清单（另含下节八张行情事实表）：`stock`、`industry`、`industry_member`、`income_statement`、`balance_statement`、`cashflow_statement`、`dividend_plan`、`additional_issue`、`rights_issue`、`suspension_event`、`trade_calendar`、`finance_news`、`collection_state`、`app_setting`、`suspension_source_date`、`stock_market_day`。

新增证券日业务表 `stock_market_day`：七个开盘啦项目独立归档，共享类型、证券及日期主键。旧 `stock_intraday` 只作为显式迁移来源，核验转换后删除。新任务默认停用，不自动下载历史。


七项有类型行情事实表：`stock_intraday_trend`、`stock_opening_auction`、`stock_minute_volume`、`stock_intraday_trade_block`、`stock_minute_entrust`、`stock_large_order_trend`、`stock_daily_quote`、`stock_daily_quote_level`。`stock_market_day`为聚合业务头，分笔块解码受契约字节上限约束；这些表与其他业务同属正式备份/恢复范围，旧维护副本另行保留。


更名事件使用`security_name_change`有类型业务表；公司全称/股票简称由独立任务采集，新增表通过scripts/create_name_change_schema.py显式维护，启动不建表。

暂停恢复终止上市使用 `security_listing_event` 结构化事件表，纳入正式备份与恢复；每项目一条 `collection_state` 保存月份集合证明，不能只恢复事件表后冒充完整。既有库通过 `scripts/create_listing_event_schema.py` 正常停机、待归档清零后显式新增空表，核对已有业务不变；应用启动不维护。Redis丢失后依据SQL月份证明补缺，来源范围及日期限制见[暂停恢复终止上市](../docs/tdx-listing-status.md)。

上市与发行资料使用 `stock_listing`，每证券保存一行类型化资料及有上限的历史沿革，纳入正式备份与恢复。既有库通过 `scripts/create_listing_schema.py` 显式新增表，维护前关闭 Empire 并排空待归档队列，核对已有业务不变；启动不建表。采集范围为当前沪深北股票池及已留存记录，不保证从未采集的退市证券完整覆盖，见 [上市与发行资料](../docs/ths-listings.md)。

## 远航版指数三组件

`yuanhang_index` 保存远航A股指数当前目录及原生市场；`ths_index_member_state` 保存同花顺网页成分可用性、数量和摘要；`ths_index_member` 保存当前成员及可靠统一证券身份。网页明确暂无时名单为空、数量NULL，不把网络失败写成暂无。

`yuanhang_index_daily_price` 保存原生可空有符号日K；`yuanhang_index_price_year` 保存年度实际键集合、内容及覆盖证明。量额保留原生口径，不套旧网页单位。最近十交易日优先，每轮补最多64个指数历史，Redis丢失从SQL可信区间恢复。

`yuanhang_etf` 保存远航ETF基金当前目录及有效状态，证券使用完整统一代码；`yuanhang_etf_daily_price` 保存来源不复权日K，成交量为份、成交额为元；`yuanhang_etf_price_year` 保存与年度内容绑定的覆盖证明。三表通过`scripts/create_yuanhang_etf_schema.py`正常停机、待归档清队并核对原业务后显式创建，启动不建表。ETF最新行情仅保存Redis完整最新值，不写SQL业务或项目状态；来源报价时间和净值日期未知。详见[ETF契约](../docs/ths-yuanhang-etf.md)。

旧同花顺两任务及旧四表已退役设计。既有数据库只用scripts/switch_yuanhang_indices.py的只读plan与显式apply维护：正常关闭Empire、待归档为0、身份和DDL匹配后建新五表，迁移合法计划并按授权删旧四表。旧插件原工作区内容存archive/ths-indices-20261116/sources.zip。启动不改表，DDL分步隐式提交并有维护报告，不声称可事务回滚。迁移和实际采集覆盖以本轮证据为准。

`security_code_alias` 保存北交所官方新旧代码关系，按旧代码和统一证券键分别索引，不依赖当前股票名单。正常关闭Empire、待归档清零后通过scripts/create_security_alias_schema.py显式新增，再由scripts/import_bse_code_mapping.py统一入队归档完整官方表；启动不迁移，不改变已有采集配置或行情请求代码。

实施ST/撤销ST使用`security_st_event`结构化共表，独立任务与归档状态；scripts/create_st_event_schema.py显式维护，启动不建表，详见docs/tdx-st-events.md。

交易规则七项共用`trading_rule_value`及`trading_rule_citation`，通过scripts/create_rule_schema.py显式增量创建；采集默认3天，范围及未核实项见docs/trading-rules.md。

股票回购保存在`stock_repurchase_plan`，通过scripts/create_repurchase_schema.py显式增量创建；程序启动不建表，现有业务与连接配置保持。每日18:00全量核验，网站间隔2000ms；回购完成不推断注销。

通达信财报解读的 `earnings_forecast`、`earnings_quick`、`earnings_disclosure`、`earnings_report`、`shareholder_count` 由 scripts/init_tdx_performance.py 显式新增，启动不迁移。

同花顺三项持有人采集使用 `holder_report` 与 `holder_member` 两表；已有库通过 scripts/create_holder_schema.py 显式新增，关闭桌面、队列零并核对已有业务，启动不迁移。参见[持有人设计](../docs/ths-holders.md)。

大小非解禁列表与共享明细分别使用 `restricted_share_unlock`、`restricted_share_unlock_detail`、`restricted_share_unlock_industry`；显式维护入口 `scripts/create_unlock_schema.py`，正常关闭Empire及待归档队列归零后新增空表并核对原业务，启动不迁移。

## 公司资本运作增量建表

新增同花顺公司资本运作须正常关闭Empire，使用 `scripts/create_ths_capital_schema.py` 先核实、再显式 `--apply`；要求待归档为零，维护前后核对既有业务不变。新表为 `capital_funding`、`capital_project`、`capital_transaction`、`capital_equity_summary`、`capital_equity_position`、`capital_ipo`、`capital_encumbrance`、`capital_release`。启动不自动建表；任务默认每天18:30且停用，启用后全池逐证券核验。字段与限制见[专项说明](../docs/ths-capital.md)。

## 远航涨跌停分析新增表维护

新增 `yuanhang_limit_pool`、`yuanhang_limit_member`、`yuanhang_limit_reason` 三张固定来源结构化表。由 `scripts/create_yuanhang_limits_schema.py` 在正常关闭程序、核实共享待归档队列及已有业务后显式新增，启动不执行迁移；上线状态及实际历史覆盖见 [实施记录](../docs/ths-yuanhang-limits-implementation.md)。

龙虎榜三表 `hot_list_day`、`hot_list_reason`、`hot_list_seat` 属于固定tdx数据，备份恢复时连同 `collection_state` 核对；新增结构只通过显式维护入口执行。

个股融资融券的 `margin_security`、`margin_daily` 保存完整证券响应证明和结构化日数据，备份恢复时连同 `collection_state` 核对。现有部署正常关闭 Empire、确认待归档为0后，通过 `scripts/create_margin_schema.py --apply` 显式追加两表；启动不迁移。

行业融资融券的 `industry_margin_day`、`industry_margin_daily` 保存完整日期证明及日期×行业的原始数值，包含有效空日和带质量异常的来源负值。停机且队列为空时通过 `scripts/create_industry_margin_schema.py --apply` 显式追加；备份恢复须连同统一 `collection_state`，程序启动不建表。

市场融资融券的 `market_margin_series`、`market_margin_daily` 保存同花顺四市场完整历史证明和结构化日数据。正常关闭 Empire 且待归档为空后运行 `scripts/create_market_margin_schema.py --apply` 显式追加两表，原业务数据保持不变；启动不建表。备份恢复须连同 `collection_state`。
东方财富明盘暗盘资金榜持久业务表为`graymarket_day`（整日集合证明）和`graymarket_daily`（证券日榜），通过`scripts/create_graymarket_schema.py`在正常停机、清队后显式新增；服务启动不自动建表。

沪深国债逆回购日线使用 `repo_daily_price` 和 `repo_price_year`。正常停机清队后运行 `scripts/create_repo_schema.py` 建表。盘中快照保存在 Redis。

远航 A 股五档回放使用 `yuanhang_level1_day`。正常停机、待归档清零后运行 `scripts/create_yuanhang_level1_schema.py --apply`。盘中最新盘口保留在 Redis。

美股分时日终写入 `us_ai_minute_day`。正常停机、待归档清零后运行 `scripts/create_us_ai_minute_schema.py --apply`；盘中按美东日期保存于 Redis 七天。

美股AI核心股日线写入 `us_ai_daily_price`，年度证明写入 `us_ai_price_year`；从已有部署升级时显式运行 `scripts/create_us_ai_schema.py`，盘中最新采样保存在 Redis。

环球指数日线使用 `world_index_daily_price` 和 `world_index_price_year`。正常停机清队后运行 `scripts/create_world_index_schema.py` 建表；盘中使用独立 Redis 最新快照。

环球商品日线使用 `commodity_daily_price` 与 `commodity_price_year`，正常停机后通过 `scripts/create_commodity_schema.py` 创建。盘中保留 Redis 最近一轮完整报价。

汇率日线新增`fx_daily_price`（结构化OHLC）与`fx_price_year`（完整年度证明）；实时只覆盖Redis最新值。两表由`scripts/create_fx_schema.py`显式维护，正常停机、待归档清队、独占锁及其他业务核对后创建，启动不迁移。

ETF份额与净值使用`etf_daily_share`、`etf_share_day`、`etf_daily_nav`、`etf_nav_year`四表；两种事实与内容证明分开，恢复时连同`collection_state`核对。通过`scripts/create_etf_fundamentals_schema.py --apply`在正常停机、待归档队列为0并持独占锁后显式追加四表，核对原业务数量及状态不变；启动不建表。字段、来源单位与用途限制见[ETF份额与净值](../docs/etf-fundamentals.md)。

ETF折算与计价证据另使用`etf_valuation_basis`、`etf_share_adjustment_event`、`etf_share_event_year`三表，不保存派生每日金额。独立维护入口`scripts/create_etf_adjustment_schema.py --apply`沿用相同停机、清队、锁及原业务核对要求，启动不迁移；该入口已实现，本轮尚未在生产执行。字段与验证状态见[来源与存储设计](../docs/etf-adjustment-storage-design.md)。

汇通财经周历正文存入 `fx678_calendar_event`，有效行数、版本和完整周摘要存入 `fx678_calendar_week`。停机清队后通过 `scripts/create_fx678_calendar_schema.py --apply` 显式建表。

央行买断式逆回购招标公告逐期限存入 `pbc_buyout_tender`。停机清队后通过 `scripts/create_pbc_buyout_schema.py --apply` 建表。
