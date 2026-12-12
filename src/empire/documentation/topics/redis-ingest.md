<!-- topic:数据库参考|Redis ingest -->
<!-- summary:待归档业务队列：查阅键名、内容、所有者与清理规则。 -->
<!-- group:Redis -->
# Redis ingest

## 用途与归属

待归档业务队列。统一入队器校验后发布，统一归档器扫描、处理并 XDEL；RedisStore 只提供连接和正式 stream 名。

`diagnostics/redis_evidence.py` 只读队列长度及至多 5 条消息的抽样，累计正文达到 256 KiB 后停止取下一条。报告区分全局数量、项目下界与未知；未遍历全队列时不能声称该项目没有待归档数据，不确认或删除消息。

## 结构与身份

键模板：`<namespace>:ingest`

类型：**Stream**。

消息 field 为 envelope：event_id、schema_version、dataset、source、job_key、batch_id、observed_at、raw_payload；raw_payload 是规范业务契约内容，不是长期原始响应库。Stream ID 由 Redis 分配。

## 读写与关联

整轮完成确认按来源、任务与批次查询归档器内存索引。仅扫描完成、尾 ID 与数量一致且无隔离阻断时使用索引，否则按固定尾界分批读取 Stream。没有新增持久键。

共享下载反馈在扫描过期或还有待扫描消息时，一次只读取得队列长度及扫描游标后第一条消息的 ID，用于估计等候数量与时长。此读取不传回正文，不推进扫描位置。

存在待处理工作时，共享下载反馈还核对 Redis 内存和本队列长度，并计入批次已预留的字节和槽位。两项均在配置低水位以内且归档近期有进展时，可利用剩余空间缓冲下载突发。

发布消息与 checkpoint revision/cursor 在同一 Lua 中提交；入队成功立即唤醒，60 秒扫描兜底。业务完整批次才归档，未知契约按归属隔离或全局阻断，原消息保留。

## 保留与恢复

用户明确要求不落盘的远航五池盘中采样，通过统一入队器的publish_volatile入口复用容量与隔离准入，再原子写专属快照键；不创建本Stream消息、不推进日终断点、不唤醒归档器。此例外仅适用于已声明的内存快照；日终结果仍执行上述入队、成功归档和清队规则。

不设置 TTL，不按日志配额截断有效业务。成功插入、更新、相同内容、可信摘要命中或旧版本确认均删除对应消息；失败保留。未收齐分页暂存；有明确新断点证明被替代的旧不完整批次才释放。

Empire Redis 采用纯内存模式。Redis 服务或电脑重启丢失本库内存值；只重启 Empire 且 Redis 仍运行不等于丢失。业务查询以 MySQL 为准，不能把本键当永久数据或备份。

## 维护与相关说明

实现归属：`infra/redis_store.py`、`pipeline/ingest.py`、`pipeline/archive.py`、`pipeline/archive_queue.py`。查询诊断有界且脱敏；维护按确切项目/来源/ID执行，不清空共享 Redis。

[存储与归档规则](help:存储与归档规则)、[数据库职责与查阅](help:数据库职责与查阅)
