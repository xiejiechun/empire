<!-- topic:数据库参考|Redis checkpoint -->
<!-- summary:采集入队断点：查阅键名、内容、所有者与清理规则。 -->
<!-- group:Redis -->
# Redis checkpoint

## 用途与归属

采集入队断点。统一入队器拥有写入，采集器通过公共接口读取和比较 revision。归档器只读判断已被替代的未完成批次。股票整轮消息入队后，归档器和确认端还用完成断点核对替代回执的批次归属，确认端另查本轮是否清队。

`diagnostics/redis_evidence.py` 只读已登记 job_key 的 revision/cursor，先核对长度，cursor 超过 128 KiB 时明确截断；诊断不推进断点。

## 结构与身份

键模板：`<namespace>:checkpoint:<job_key>`

类型：**Hash**。

revision 为递增比较交换版本；cursor 为对应来源规范 JSON，记录业务批次、位置、范围与 phase。job_key 是来源生命周期身份，不等于页面 ID。

股票上市与发行资料、个股融资融券在同一个断点 Hash 的 scope_codes 字段保存当前批次的有序统一证券代码 JSON 数组，分别最多 15000 和 30000 只。统一入队器在首次请求前把名单与带 frozen_scope 标志的游标按 revision 一起提交。逐证券入队只更新游标，完成时原子移除名单。断点中的 scope_hash 使用各来源既有身份口径；恢复时校验数量和摘要。旧断点在实际采集时自动过渡；名单仅随该断点存在，Redis 丢失后从 SQL 覆盖重新规划。

远航日线与金融contract2游标的scope_codes保存本轮完整有序证券名单，scope_hash为该名单SHA-256，next_index始终解释为原名单位置。scope_codes格式d1：六位代码乘3加BJ/SH/SZ市场序号的三字节正差值流，经zlib/Base85编码；最多15000证券、解压45000字节、编码14000字符，公共游标16KiB上限不变。完整流、身份、顺序和摘要均校验，损坏或超界保留断点报错。首个来源请求前由统一入队器CAS保存；collecting、current_plan及awaiting_archive阶段复用原名单、批次及截止日，当前名单增删不重绑、不重复已完成前缀，整轮归档完成后的新批次使用最新名单。名单随原键保留/替换，无单独键或SQL快照，不复制到运行记录；Redis丢失按SQL覆盖恢复。旧游标无scope_codes仅在当前名单摘要完全匹配时于实际采集CAS补充，不匹配走显式维护，启动不迁移。

远航金融的deferred按证券保存来源可用性证据：status区分deferred_prelisting上市前与deferred_initial_capital已上市初始股本尚未就绪，保留上市日、来源截止日、native_status、来源日期、节点及缺字段380/已见字段1、402、407，不保存响应正文。存在后者时整轮清队后phase为source_gap，不能冒充完整覆盖；同日同截止日复查由retry_deferred标记，只规划原冻结名单中的延期集合。中断重试的current_plan与位置仍原子恢复，跨日也先完成原批次。补齐后删除对应证据；已完成来源缺口轮的新日恢复正常每日核验并使用最新名单。上述字段复用原键与公共CAS，Redis丢失后重新核实来源及正式库。

远航五档日终出现历史盘口数值缺口后，index 和 last 保留在首个缺口之前，scan 保存同批次独立扫描位置。first_gap 记录首个异常证券日，gap_count、gap_days 和 gap_index 分别记录缺口数、涉及交易日数和最近缺口的日期序号。有效记录与扫描位置原子发布。整轮归档确认后仍有缺口时为 source_gap。下轮或 Redis 丢失后按日线和已归档证券日差集补查。

ETF日K同样以scope_codes/d1和scope_hash冻结有序.SH/.SZ身份（最多5000只），复用上述有界编码，不存目录名称。pool_hash和selection_hash保留本轮旧目录/选择信息，已有冻结证明的续采不以当前目录重新解释位置；work仅为普通backfill最多64只的有序子集，current_plan/next_year保留半证券，trades/through固定本轮日期，pages/collected/batch_id继续原批次。新名单和选择在整轮归档后的下一批次采用，scope_codes不复制到运行结果。旧断点摘要匹配可在实际采集CAS补证明，不符仅通过maintain_yuanhang_etf_scope.py在停机、清队和正式归档确认后备份/CAS维护，保留原批次及页号，从SQL覆盖重规划；已有损坏证明不得重绑，无新键、表或启动迁移。

东方财富资金榜的planned/sample_dates复用本轮已选日期，maintenance_slot记录收盘复核窗口；整轮归档后补记完成窗口，历史补缺不推进此标记。回购refresh保存since/full_observed_at及增量范围，proof_published表示组合证明已入队，coverage_count/coverage_digest记录全SQL集合；仍须整轮归档清队，不能以局部下载摘要代替完整集合证明。

## 读写与关联

准入及隔离复核通过后与消息原子发布，失败不推进；支持显式无正文状态更新也通过公共 CAS。complete 表示入队结束，不能冒充 MySQL 已可查询。

## 保留与恢复

无 TTL；只重启应用且 Redis 仍运行可续跑。Redis 丢失后按 SQL 确认边界和来源规则重建；未归档断点不从 SQL 伪造。

Empire Redis 采用纯内存模式。Redis 服务或电脑重启丢失本库内存值；只重启 Empire 且 Redis 仍运行不等于丢失。业务查询以 MySQL 为准，不能把本键当永久数据或备份。

ETF折算任务复用checkpoint，冻结证券年度前缀清单、index、pages、collected及fetch/awaiting_archive/complete阶段；清单采用既有列名一次编码、zlib/Base85压缩，解压至多1MiB/10000单元，公共16KiB断点上限不变。完整单元与下一断点原子入队，继续下载，整轮才等归档。

## 维护与相关说明

实现归属：`pipeline/ingest.py`、`pipeline/archive.py`、`features/capital_actions/query.py`。查询诊断有界且脱敏；维护按确切项目/来源/ID执行，不清空共享 Redis。

[采集断点](help:采集断点)、[数据库职责与查阅](help:数据库职责与查阅)


远航三个指数组件分别保存目录、成分和日K断点。成分保存最多1000个指数代码与已入队位置；日K保存有界工作清单、当前范围和下个年份，不保存日K正文。整轮归档清队才完成；Redis丢失按SQL范围补缺，目录和成分可重读当前快照。

分红@3断点保留组装后已入队证券位置、范围摘要、force_history强制完整核验选择和最终归档阶段，不保存报告期响应正文。报告期尚未完整组装时失败不推进；继续采集按SQL完整证明重建必要报告期集合。旧@1/@2断点须通过scripts/migrate_dividend_identity.py显式失效；SQL中的历史日期发现证明与内存断点分别管理，Redis丢失仍可复用有效SQL证明。

资本范围检查只读此键的scope_changed与phase；来源范围已变化且尚在fetch/awaiting_archive时不沿用旧完整证明。读取失败回SQL，不改断点或用户策略。

quote显式有限运行把最多50证券、起止日及本轮proxy_priority放入cursor.request，继续使用同一job_key及公共CAS。待归档范围不允许换成另一范围；完成范围不能授权不同范围短路返回，也不推进全池每周复核标记。无参数日常任务仍按原全池生命周期，有限运行不保存日常策略。

ths-holders-v1使用format=2游标，记录本轮started_at、必要单元数、已入队页数、扫描位置和来源缺口摘要，不存全股票清单或报告正文。空名债券已确认后不冻结扫描，真正失败保留未确认状态；等待归档阶段只在本轮末执行。旧游标通过scripts/migrate_holder_checkpoint.py在程序关闭且共享队列为零后备份及CAS重置，保留递增revision、SQL和历史；不支持启动隐式转换。

旧游标维护同时仅失效ths_holders/ths的统一指纹及到期索引，使下次必要页面更新回SQL确认并自然保存fingerprint_hash；不为补该字段提前请求、不删除业务数据或缺口，不影响其他来源缓存。否则旧证明缺绑定字段时，长期热缓存会使SQL确认日期持续落后，导致重复计划。

通达信按市场拆分的完整响应断点用 unit_base 保存该期开始前的计数与滚动摘要；来源变化后仅重建该期，历史页码不回退。旧断点缺少起点时须停机，通过精确归档证明链校验后显式补齐，不在运行时猜测或清空。

通达信财报解读和解禁以force保存本轮强制核验选择，中断后继续保持；新普通轮次不继承上轮force。未到期完整单元按SQL证明推进扫描位置和滚动摘要，不虚增入队页码。停复牌、上市状态与解禁的失败复用材料只存有界进程内存，不写此键；重启后按原完整单元安全重下。
