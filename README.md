# Empire

采集项名称按数据内容展示，平台由分组标识；已归档项遵循相同命名。“同花顺行业”保留指定名称。重命名不改变任务身份、已保存计划或数据。

新版“市场观察”菜单下提供[多指标观察日历](src/empire/features/observation_calendar/docs/help/overview.md)，在月历中对照指数行情、市场两融和十二品种汇率日线，支持已选指标逐项设置、计算融资买入/偿还比、高亮、本机视图保存及导出。“每日复盘”提供整体行情、资金流向、连板梯队、晋级断板、核心判断和次日观察。选股菜单支持条件选股、个股走势、量价对照和因子分组研究。[计算口径与限制](docs/market-review.md)

面向个人的 A 股投资研究桌面系统，使用 Python，优先支持本地 Windows。

第一阶段围绕行情与公告采集、选股和策略回测建设；当前仅提供研究和决策辅助，暂不接入券商或实盘自动下单，保留未来通过插件扩展交易能力的边界。

项目使用小内核与内部插件：稳定内核负责启动、插件生命周期及能力契约，采集、存储、调度和业务页面由内部插件提供。业务代码按功能归拢，纯解析函数和普通控件无需单独注册；下载、代理、归档与调度始终共用唯一公共实现。实施顺序与边界见 [模块化优化方案](docs/architecture-evolution-plan.md)；逐项执行和交接从 [实施与验收手册](docs/architecture-evolution/README.md) 开始。A～F 的组织迁移与公共治理已完成正式发布和同包真实桌面验收；严格来源与历史数据准备的失败范围仍保留，见[最终逐项报告](docs/evidence/architecture-final-2026-10-21.md)和[状态账本](docs/architecture-evolution/status.md)。

Windows 环境直接连接本机运行或已有的 Redis / MySQL 服务，不使用 Docker Desktop 或 WSL2。应用升级与数据库结构修改分开；需要改表时直接在现有 MySQL 中按需执行 SQL，不默认搬迁或重写历史数据。

## 当前状态

[多档冲高与低开风险](docs/overnight-thresholds.md) 检验 2% 到 8% 各档的选股日门槛、次晨冲高预测、逐帧买一触发和动态退出。见[三段扣费回放与分档图](docs/evidence/overnight-thresholds-20261216.md)。

[次晨冲高与量价对照](docs/overnight-contrast.md) 回查 14:50 涨幅相近股票的前二十日走势和分时量能，检验同日换股、买一涨到 3% 后的卖点及 09:35 放量后的等待收益。见[三段回放及配对图](docs/evidence/overnight-contrast-20261216.md)。

[隔夜买入排序和动态卖出](docs/overnight-joint.md) 对比 14:50 涨幅第一、神经网络和组合排序，核对次日开盘十分钟的涨幅、量能与扣费结果。见[两段回放和换股实例](docs/evidence/overnight-joint-20261216.md)。

[隔夜持仓的神经网络卖点研究](docs/overnight-neural.md) 用竞价、日 K 和开盘后量价判断提前卖出的净回款与未来三分钟买一变化，核对手动反应时间和同日其他股票。见[同时间对照与分时图](docs/evidence/overnight-neural-20261216.md)。

[隔夜持仓动态卖出](docs/overnight-adaptive.md) 从次日开盘竞价开始，按历史日 K、盘中量价和买盘变化判断是否提前卖出，模拟成交截止到 09:55:00。见[卖点对照和分时案例](docs/evidence/overnight-adaptive-20261215.md)。

[隔夜分时近邻与日 K](docs/overnight-forward.md) 逐日匹配历史相似股，核对次日量价、同日换股、收盘撮合与不同卖点，单列末日待结算持仓。见[回放图表与结果](docs/evidence/overnight-forward-20261215.md)。

[早盘回落与午后修复](docs/overnight-reclaim.md) 在成交额前 600 名中分三池核对午后收复幅度、上涨区间成交量与次日冲高，逐日列出自然名单和一个手动目标。见[账户结果、每日清单说明与复跑入口](docs/evidence/overnight-reclaim-20261215.md)。

[隔夜选股与市场环境](docs/overnight-climate.md) 在成交额第 121 至 840 名分三池检验昨日强股溢价、上涨家数占比和早盘放量后的走势。见[逐日回放和次日量价结果](docs/evidence/overnight-climate-20261215.md)。

[隔夜局部量价形态](docs/overnight-shape-transfer.md) 在成交额前 120 名和第 121 至 360 名逐日核对缩量后放量、午后价量与早盘冲高回落，导出自然名单和单一手动目标。见[回放结果与复跑命令](docs/evidence/overnight-shape-transfer-20261215.md)。

[前五日分时与日 K 匹配](docs/overnight-multiday.md) 从历史次日开盘十分钟冲高的股票反查量价路径，按天统计自然过关数、唯一目标和模拟成交。见[图形比较与回测](docs/evidence/overnight-multiday-20261214.md)。

[隔夜形态与放量时段](docs/overnight-setups.md) 固定早盘及尾盘涨幅门槛，比较回调、横盘收窄、价格位置和不同时段的成交量，在成交额第 361 至 600 名复核。见[跨池与跨时期结果](docs/evidence/overnight-setups-20261214.md)。

[日 K 与次日早盘研究](docs/overnight-candles.md) 按 14:50 涨幅分组，把此前 20 日的形态、趋势、量能与当天分时配对，比较次日冲高和每五分钟量价，模拟跨池每天手动申报一只。见[图表与扣费结果](docs/evidence/overnight-candles-20261214.md)。

[隔夜选股跨股票验证](docs/overnight-transfer.md) 用成交额前 120 只观察涨停数量，在第 121 至 240 名及[第 241 至 360 名](docs/overnight-cohorts.md)检验历史联动、量能、手动申报名额和早盘卖点。见[数据采集清单](docs/evidence/overnight-data-needs-20261213.md)。

[涨幅与次日分时研究](docs/overnight-paths.md) 用 `python -m scripts.overnight --paths --gain 3` 研究 14:50 上涨至少 3% 的股票，匹配历史价格形状和五分钟成交量分布，比较次日分时、冲高概率及模拟交易净收益。涨幅门槛可调。

[14:50 隔夜选股研究](docs/overnight-1450.md) 用 `python -m scripts.overnight --auction` 读取已归档的沪深北五档，模拟 14:58 手动限价、15:00 收盘撮合及次日 10:00 前卖出。`--similarity` 可单独回看早盘十分钟涨幅达到 3% 股票的前日分时和历史近邻。[低开风险研究](docs/overnight-risk.md) 用 `--risk` 比较过去 60 日开盘表现、当日量价、弱市空仓、限价折让与缩量回落卖出。

[联动与仓位研究](docs/overnight-peers.md) 用 `--peers` 加入过去 40 日走势相关股和前三日资金榜，检查各因子的早盘触及率、低开率与扣费收益，并在同一份名单上比较等权、低风险加权与反向分配。

已接入数据的详细内容、来源、历史范围和使用限制见[查看结果与数据清单](src/empire/documentation/topics/desktop-results.md)；逐任务及逐表的实际数量、日期与未核实范围见[2026-11-02 数据存量盘点](docs/evidence/data-inventory-2026-11-02.md)。能力清单与实际采集存量分开，盘点不是实时覆盖承诺。

新增[ETF份额与历史净值](docs/etf-fundamentals.md)：两所精确份额、天天基金完整历史净值明细，与独立[折算与计价依据](docs/etf-adjustment-storage-design.md)任务共用下载、入队和归档。复盘对合格样本作比例与逐户舍入校正，按需查两日底稿及排除原因；缺失不填零，实际归档与发布进度另记证据。

新增[通达信行业融资融券](docs/tdx-industry-margin.md)：按完整日期补齐2016年起历史，近期回看与90天分组修订核验，负数原值保留并标注来源质量。开发验收与实际历史进度分别记录。

新增[通达信个股融资融券](docs/tdx-margin.md)：每股一次请求10000条完整历史，结构化保存融资融券数值，预览展示页面派生指标；停牌历史缺失成交量、成交额或价格时保留未知。开发、抽样及发布状态分别见专项证据。

新增[远航涨跌停分析](docs/ths-yuanhang-limits-implementation.md)：涨停板、涨停冲刺、连板池、炸板池、跌停板及跨池证券日原因；支持历史补缺、日终增量与修订核验。开发和代理实采已通过，发布及生产历史覆盖见专项实施记录。

新增[通达信重要股东持股变动](docs/tdx-shareholder-changes.md)：每页10000，按变动截止月份完整核验，补充页面日期目录以外历史；公告日期单独保留。

桌面与可靠采集管道已实现，已接入股票列表、财经快讯、交易日历、历史停复牌、分红送转、增发、配股、同花顺三大财报、当前行业、[远航指数目录、成分及日K](docs/ths-yuanhang-indices.md)以及开盘啦题材列表和题材详情。选股使用已归档行情，显示相对前一交易日的报价覆盖率、缺值和价格异常。具体来源范围与验证边界见下方说明和实现状态。

- [架构设计与实施阶段](docs/architecture.md)
- [需求基线、默认方案与待确定事项](docs/architecture.md#1-需求基线与设计假设)
- [Redis 到 MySQL 的归档与恢复](docs/architecture.md#6-数据管道归档与断点恢复)
- [跨插件共享采集频控](docs/architecture.md#7-跨插件共享采集频控)
- [已实现功能与验证边界](docs/implementation-status.md)
- [Windows 服务与容量配置](deploy/windows-services.md)
- [故障恢复与隔离演练](docs/recovery-runbook.md)
- [依赖与供应链治理](docs/dependency-governance-review.md)
- [独立分发与配置路径](docs/portable-distribution-review.md)
- [文档契约与稳定证据](docs/documentation-governance-review.md)
- [程序内说明维护](docs/documentation-maintenance.md)：修改本业务权威片段，在发布冻结前运行 `scripts/documentation_build.py generate`；`storage_reference.md` 是自动生成资源，禁止手工维护。
- [新浪股票列表：字段、采集与续跑](docs/sina-stock-list.md)
- [当前股票目录：同花顺完整单页与采集任务归档还原](docs/stock-directory.md)
- [开盘啦七项行情退役及缓存优化](docs/kaipanla-market-retirement.md)

数据预览按业务类型呈现：月历、新闻阅读流、公司档案、事件时间线、财报矩阵、行业/指数目录及行情图；精确原值与来源限制保留，跨页跳转带证券身份，返回保留查询状态。详见[桌面操作](docs/desktop-guide.md)。

## 启动

动态代理采集已接入：在采集任务中按项目设置，在网站频控设置各出口和总上限，代理池页面查看在线设备及直连回退。公共策略缺省为代理优先、允许直连回退；用户已保存的选择优先，配置下一轮生效；详见 [动态代理采集](docs/proxy-collection.md)。

当前机器双击项目根目录 `Empire` 快捷方式，或 `dist/EmpireDesktop/Empire.exe` 打开 React + Ant Design 桌面。配置固定为该 EXE 同目录 `config.toml`。这是依赖当前项目、Python 环境和 Electron 的本机启动版，不能单独复制到其他电脑。

旧 Qt 客户端、窗口代码和 PyInstaller 专属打包入口已退役；设计预览保留。源码启动使用 `start.ps1` 或 `python -m empire run`，均进入 Electron。重建本机启动器使用 `python scripts/build_desktop_launcher.py`，默认保留 `dist/EmpireDesktop/config.toml`。

`build.ps1` 与 `verify-release.ps1` 保留统一验证入口，检查后构建新版本机启动器，不再生成旧 Qt 程序；独立安装包尚未实现。旧容量证据失效等门禁失败须如实处理，不能当作发布成功。退役范围与验证见 [旧客户端移除记录](docs/legacy-client-retirement.md)。

当前桌面以采集管理为主，数据预览和运行记录在对应任务内查看。预览按每个项目登记业务字段、单位和阅读布局：财报科目矩阵、行情走势、交易月历、股东名单、龙虎榜席位、新闻正文、目录成员及公司事件；详情返回保留原查询条件和页码。逐项清单见[项目预览核查](docs/evidence/project-preview-inventory-2026-10-29.md)，使用说明见 [客户端说明](desktop/README.md)。

“采集管理 → 下载资源”支持按 100、200 至 1000 台规划出口设备一键生成容量推荐，默认 100 档为 128 下载窗口和 512 MiB 共享缓冲；也可分别设置单响应/文件大小、磁盘配额及文件并发。推荐只填容量草稿，不修改网站每 IP 频控或任务代理开关；保存到 MySQL 后正常重启软件生效，不中断当前采集。设备数不等于独立出口 IP 数，实际并发随在线出口、网站规则、预算和页数变化。详见 [下载资源边界](docs/download-resources.md) 与 [出口容量验收](docs/exit-capacity-review.md)。

股票列表页支持沪深北市场筛选、搜索、分页与复制选中行（Ctrl+C），只展示最新完整归档结果。界面操作见 [桌面使用说明](docs/desktop-guide.md)。详细说明见 [采集中心与统一管理](docs/collection-management.md)。也可关闭桌面后运行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m empire collect-stocks
```

项目统一代码采用 `000001.SZ`、`600519.SH`、`920000.BJ` 格式，原始六位代码保持字符串类型。

本地密码位于程序目录 `config.toml`；可以用 `EMPIRE_MYSQL_PASSWORD` 和 `EMPIRE_REDIS_PASSWORD` 环境变量覆盖。日志、单实例锁和插件启停偏好仍位于 `%LOCALAPPDATA%\Empire\`，采集断点位于 Redis。旧用户配置或旧版 `config/local.toml` 通过 `python scripts/migrate_program_config.py --source <旧文件> --destination <目标config.toml>` 显式复制，拒绝覆盖不同目标，不作为运行时兼容路径。任务与网站频控配置保存到 MySQL，电脑重启后仍保留。当前版本数据库升级须正常退出后显式运行 `python scripts/migrate_collection_state.py`，详见 [统一状态维护](sql/changes/2026-09-26-collection-state.md)。

## 新环境准备

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
Copy-Item config/app.example.toml config.toml # 仅首次源码配置；已有文件不要覆盖
```

编辑本地连接配置后，执行只读检查与首次建表：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m empire doctor
.\.venv\Scripts\python.exe -X utf8 -m empire init-db
```

`init-db` 在目标数据库按 `sql/schema.sql` 创建缺失的正式表，包含股票、新闻、日历、停复牌、增发送配、三大财报，以及 `collection_state` 统一状态表和 `app_setting` 配置表；应用启动不自动改表。已有表的结构升级通过对应显式维护入口执行。

已有项目排错可运行 `python -m empire doctor --project sina-news --output diagnosis.json`；需要具体错误正文时增加 `--error-id <确切ID>`。报告只读、有次数/时间/体积预算，逐项显示取得的证据和未完成原因；不会启动采集、归档或清理错误，有限查询不替代完整性验收。桌面进程内的即时隔离状态无法从 CLI 获知时明确显示未知。用法与限制见程序内“任务失败与数据未更新”。

## 开发入口

每次任务先按 [开发、排错与交付流程](docs/development-workflow.md) 确认范围、共享工作区、反例和验收证据。该文档包含任务记录模板，并区分现有门禁和待建工具，不新增用户逐步审批。

新增或修改采集功能先阅读 [项目协作约定](AGENTS.md) 和 [新增采集功能开发指南](docs/collector-development-guide.md)。指南集中说明插件登记、公共下载/入队/归档路径、业务专项测试和交付核对清单；不要求复制既有采集器或新增通用框架。

## 验证

```powershell
.\verify-release.ps1
```

完整门禁先核对依赖及文档契约，再使用隔离测试命名空间访问本地 Redis/MySQL，不清空共享数据、不执行结构迁移，也不会发布到外部。文档契约覆盖相对链接、正式表、配置位置、容量默认值、Redis/MySQL 持久化边界和脱敏发布基线。仅做快速开发检查时仍可分别运行 Ruff、Mypy 和目标测试，但不能把它称为发布验收。

集成测试默认跳过。需要连接已配置的服务时显式开启：

```powershell
$env:EMPIRE_INTEGRATION = '1'
.\.venv\Scripts\python.exe -m pytest tests/integration -q
Remove-Item Env:EMPIRE_INTEGRATION
```

集成测试使用独立命名空间和随机事件身份，只清理本次测试的数据。不会清空 Redis 或业务表。

存储说明位于“说明文档 → 数据库参考”，每张 MySQL 表、每类 Redis 键都有独立结构、归属与生命周期条目，可离线搜索。仓库入口为 [数据库参考](docs/database-reference.md)。运行记录页面分为采集、归档、错误三个标签：每个项目分别保留最近 100、100、300 条，仅存 Redis，不归档。

MySQL 使用 stock 保留当前股票列表、collection_state 保留每项目一条已归档状态、finance_news 保留历史新闻、trade_calendar 保留交易与休市日期、suspension_event 保留沪深 A 股停复牌事件；不保存每日完整股票快照或成功 HTTP 原文。规范化业务数据进入 Redis 后立即唤醒统一归档器，60 秒周期扫描作为恢复兜底；事务提交、确认已有相同内容（含可信摘要命中）或确认消息过时后，均删除对应队列消息。失败保留重试。统一 SHA-256 摘要默认每数据集/来源最多 10000 条、7 天过期，可信缓存命中完全不访问 MySQL，缓存缺失自动回 SQL 核对，详见 [统一归档去重](docs/archive-deduplication.md)。错误原文样本只留 Redis，每条最多 64 KiB，并保存脱敏、截断和摘要信息。

错误应先修复并验证，再选中具体记录清除。清除使用精确记录 ID，不影响操作期间新产生的错误；查看页面和后续采集成功都不会自动清理。

新浪财经新闻的增量范围、断点和使用方法见 [新浪 7×24 新闻](docs/sina-news.md)。在“财经快讯”查看结果，在“采集任务”设置自动更新；新任务默认仅手动。

按最新确认，Redis 采用纯内存模式，服务或电脑重启会丢失待归档数据、断点、下次执行时间和记录；配置仍在 MySQL，启动后重建计划。只重启应用可恢复原运行状态。新闻每页 50 条，初始化仅第一页，后续接上上轮 ID 即停止翻页。所有数据插件应跳过完全相同内容的业务写入；股票无变化不替换，新闻和日历无变化不刷新观测时间。MySQL 已重启应用日志关闭配置，并已清理旧日志；redo/undo 为正常运行所需文件。维护详情见 [减少磁盘写入](sql/changes/2026-09-23-low-write.md)。

[巨潮 A 股交易日历](docs/cninfo-calendar.md) 首次补齐 1990-12-19 至下一年年底，之后维护本月至下一年 12 月，并补齐历史缺月。在“交易日历”按月查看交易、休市及未采集日期，在“采集任务”设置更新计划。命令行入口为 `python -m empire collect-calendar`。

后台按多项目规模组织：数据目录按分类/来源检索，任务列表和采集记录分页，详情独立展示，业务页面按需创建；见 [可扩展工作区](docs/scalable-workspace.md)。

通达信增发送配新增 `dividend_plan`（分红送转）、`additional_issue`（增发）、`rights_issue`（配股）三张独立业务表，仍共用 `collection_state` 每项目一行状态。旧建表脚本 `scripts/migrate_capital_actions.py` 已退役，应用启动不改表；现行历史契约维护入口为 `scripts/migrate_dividend_identity.py` 与 `scripts/migrate_issue_availability.py`。分红现按报告期单次容量10000批量取历史，旧@1/@2须关闭程序运行 `scripts/migrate_dividend_identity.py` 无损维护；增发、配股原本已用10000容量。生命周期、来源口径与操作见 [通达信增发送配](docs/tdx-capital-actions.md)。

## 已接入数据与说明（2026-10-01）

“采集管理 → 选择采集项 → 数据预览”可查询股票列表、财经快讯、交易日历、历史停复牌、分红送转、增发、配股及利润表、资产负债表、现金流量表。按名称、分类、来源或表名搜索，选择记录查看明细；各采集项目在“采集管理 → 采集任务”独立设置计划。

“数据准备”按因子研究、策略回测、长期价值研究选择必需输入；支持MySQL库存精确盘点、来源集合完成筛选、缺口与JSON导出，首次打开不自动全库深检。检查每份数据的声明范围、缺口与用途；目录里的规划项不代表已开发，采集完成也不代表质量和历史信号用途全部通过。增发送配显示成功入队、核验证券、失败和连续进度，成功入队不等于全部归档，有缺口不能显示完成。

程序内“说明文档”提供快速开始、采集与计划、查看结果、连接与资源、常见问题五篇操作说明。详细来源规则见 [通达信增发送配](docs/tdx-capital-actions.md)、[增发详情](docs/tdx-issue-details.md)、[同花顺三大报表](docs/ths-financial-statements.md) 和 [数据准备](docs/data-preparation.md)。财报金额含来源舍入，缺值及合计矛盾在来源质量中标记；无公告日期，不宣称历史公告前选股可用。实采范围以各项目证据和当前查询为准。

说明文档支持跨分类搜索、本页章节跳转和相关主题导航。开发维护与自动覆盖门禁见 [说明文档维护](docs/documentation-maintenance.md)。

当前行业：已接入同花顺 thshy 行业名单与成分股票，每行业以 size/1000 单次获取完整响应，只保留最新集合，不记录变化历史；从数据目录浏览，并在数据准备独立验收。详见 [同花顺当前行业](docs/ths-industries.md)。

## 2026-10-29 开盘啦行情退役

开盘啦仅保留题材相关功能，七项行情的采集、预览及运行配置已移除。历史数据尚待用户选择保留或删除。见 [退役记录](docs/kaipanla-market-retirement.md)。

## 开盘啦存储与设计门禁

七项各自使用证券日业务头与类型化事实表，分笔按200点无损压缩块保存；数据页从SQL有界分页，覆盖规划只读业务头。旧证券日JSON通过显式维护入口迁移，启动不改表。字段、公共设计门禁及容量限制见[业务设计规范](docs/database-design-standard.md)和[实施方案](docs/kaipanla-storage-optimization-plan.md)，当次结果见[交付证据](docs/evidence/kaipanla-storage-optimization-2026-10-05.md)。

通达信公司全称与股票简称更名分别接入采集与浏览，默认每天北京时间18:00核验全部来源历史；采集完成与缺名/断链数据质量检查分别显示。见[公司与股票更名](docs/tdx-name-changes.md)。
上市与发行资料：同花顺发行详情已接入独立任务，逐证券补齐当前沪深北股票池，默认每天18:00补缺、每七天回查。数据浏览搜索“上市与发行资料”；不提供完整退市证券及重新上市历史。新表显式维护及字段/恢复见[说明](docs/ths-listings.md)。

## 通达信暂停恢复终止上市

独立采集、查询和数据目录页面保存暂停、恢复、终止上市三类事件，日期取来源日历。默认每天北京时间18:00补缺并回查最近一个月，已保存计划优先；不推算最后交易日，不宣称完整重新上市历史。初始化查询范围1990-12-19至本轮启动日，支持范围不代表已采完。来源、生命周期、结构化事件表及显式新增表入口见[暂停恢复终止上市](docs/tdx-listing-status.md)。

自算复权因子与前后复权行情：从数据目录搜索“复权因子”，复用已归档通达信事件和开盘啦收盘后价格，展示完整范围日K线、均线与缩放，严格复权缺输入或方案歧义不输出；原始行情仍可独立查看。范围及操作见[复权说明](docs/adjustment-factors.md)。

说明入口使用分组目录和摘要，数据手册采用统一章节；源码变化须核对受影响功能的对应说明，采集任务与数据页均有覆盖登记。正式维护入口见 [说明文档维护](docs/documentation-maintenance.md)。

北交所官方历史新旧代码关系可显式导入并按两端代码查询，见[代码映射说明](docs/bse-code-mapping.md)。

指数正式路径为[同花顺远航版三个组件](docs/ths-yuanhang-indices.md)：远航A股指数目录、同花顺网页当前成分、远航原生日K。使用五张结构化业务表，来源暂无成分为空且数量未知，日K缺值和异常保留；旧四表由显式维护入口按已授权范围删除，启动不迁移。

通达信实施ST与撤销ST为两个独立任务与数据浏览页，默认每天北京时间18:00完整核验，保存前后简称、原因及行业；不单独裁定每日ST状态。详见[来源说明](docs/tdx-st-events.md)。

数据准备范围现按 A 股日频回测、股票估值及股东/资金流/融资融券策略因子筛选；具体保留与移出项见[用途范围](docs/data-preparation-scope.md)，日常入口与缓存行为见[数据准备](docs/data-preparation.md)。现有新闻采集和业务记录保留。

交易规则与税费七项独立任务支持已审核官方文件初次核验及3天计划，参数与必要引用结构化共享存储；沪深北2026普通竞价规则、印花税2022/2023生效段和过户费2022公告分别采集。本次只需当前规则；沪深数值T+1交收依据、当前递增数量、北交所涨跌价舍入及现行过户费完整表仍未满足数据准备；见[规则范围](docs/trading-rules.md)。

东方财富股票回购：`eastmoney-repurchases`任务与`stock_repurchase_plan`正式表，数据目录按需打开方案列表及详情；固定2000ms、每日18:00全量核验。字段、生命周期、显式建表和容量证据见[股票回购](docs/eastmoney-repurchases.md)。回购完成不推断注销。

## 通达信财报解读五项（2026-10-12）

业绩预告、快报、披露时间、报告及股东户数分别登记独立任务、结构化表、查询和按需数据页面。每页10000已实测；四报告按季度完整响应并行预取，户数按证券历史预取，按序校验入队，整轮后等待归档。实际已归档进度与最终部署见带日期证据，不以接口支持范围冒充采完。操作、字段、恢复及限制见[通达信财报解读](docs/tdx-performance.md)。

同花顺前十大股东、前十大流通股东、十大债券持有人由一个股东研究任务一次下载全部栏目，保留三个数据目录页，共用结构化 `holder_report` / `holder_member`。每日18:00、代理优先，新任务初始停用；当前页面窗口、变动公告与来源缺序号限制见[持有人说明](docs/ths-holders.md)。

大小非解禁个股与对应股东明细通过一个通达信任务采集，列表参数10000000；列表事实与共享请求组明细分表，完整月市场统一归档。使用、生命周期、来源日期限制及验证范围见[大小非解禁]( docs/tdx-unlocks.md)。

采集任务提供“运行详情 / 任务配置 / 采集规则”，可逐任务查看接口参数、生命周期、日期边界和Redis/MySQL去向；维护遵循[采集规则规范](docs/collection-rules-standard.md)。

同花顺股东研究的名单边界、债券并列排名、退出未知比例及栏目未提供规则见 [持有人说明](docs/ths-holders.md)。来源异常继续后续证券并保留首缺口，整轮失败不冒充完整；错误排查结果见 [本次处理记录](docs/evidence/ths-holders-errors-delivery-2026-10-14.md)。

支持通达信大小非解禁行业：可得月汇总数量、市值及比例，保存估值基准日，数据目录搜索同名数据。

同花顺股东研究保留来源比例缺值和汇总矛盾原值，查询显示来源质量异常；数据准备分别核验集合覆盖和质量限制。必需数量/身份/日期及结构错误仍保留断点，继续后续证券。

公司资本运作（同花顺）：募集资金来源、项目投资、收购兼并、股权投资、参股IPO、股权转让、关联交易、质押/冻结及解除；一次响应全部栏目，原币种与已存历史保留。入口和限制见 [使用说明](docs/ths-capital.md)。

## 公司行动与复权代码定位

[通达信增发送配](src/empire/features/capital_actions/README.md) 与 [自算复权](src/empire/features/adjustment/README.md) 各有独立业务包；复权通过公开规范读取已归档事件和行情，并在同一个数据库快照中验证输入。

股东回报：数据准备保留主题总检查；分红具体产物及分红送转页面提供已实施名义每股含税派息汇总和区间名义现金股息率。后者需精确交易日未复权盘后价格及区间股数基准证明，缺失或不可比时阻断，不退用更早价格；两项均不是到账收益。P2已发布并完成固定范围同包桌面验证，但严格代理固定样本仍失败；持仓现金、回购汇总及稀释尚未实现，原历史失败保留。见[本批状态与矩阵](docs/evidence/shareholder-return-p2-2026-10-22.md)。

2026-10-29：开盘啦仅保留题材任务，七项行情功能退役；远航财务摘要容量独立，任务详情提供归档读写统计。退役范围、历史数据保留及验证边界见 [实施说明](docs/kaipanla-market-retirement.md)。

### 新版客户端离线帮助

新版采集客户端从顶栏“说明文档”或右上角问号阅读 [新版使用指南](src/empire/documentation/topics/desktop-client.md)，支持全文搜索、章节跳转与相关说明。新版帮助仅展示五篇日常使用说明，来源细节查看任务内“采集说明”，技术参考保留于仓库；新版启动方式与适用限制见 [客户端说明](desktop/README.md)。

## 通达信龙虎榜

个股龙虎榜已接入独立任务与数据目录，默认每天北京时间19:30；首次全部来源历史，后续补缺及90日回查。详见 [来源契约](docs/tdx-hot-list.md)。

同花顺市场融资融券支持沪深京合计及分市场完整历史，使用说明见[市场融资融券](docs/ths-market-margin.md)。
# 东方财富明盘暗盘资金榜

采集管理新增“明盘暗盘资金榜（东方财富）”，任务内分别查看已归档日榜和Redis盘中资金榜。默认每轮结束60秒后再运行；盘中仅Redis，15:30后复核近三日并有界补缺、归档。每页100条，完整集合才发布；已核实起点为2026-05-11，实际历史覆盖见实施记录。资金为来源模型测算，不是实际暗盘成交。实施及上线证据见[实施文档](docs/eastmoney-graymarket-implementation-plan.md)。

汇率采集分为两个任务：实时每轮结束60秒后仅覆盖Redis最新值；历史日线每日北京时间09:00集中补缺与归档。详见[实施记录](docs/ths-fx-implementation-plan.md)。
