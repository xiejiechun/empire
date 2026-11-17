# 远航未完成批次股票范围变化处理（2026-11-17）

## 处理前登记与维护设计

项目`ths-yuanhang-financial`，本次范围错误ID为`14dfae01e23f4f2b97e7f985734b70dc`、`d2d480cc95bf40589e8140208908be92`。只读诊断分别保存于`build/ths-yuanhang-financial-scope-before-20261117.json`及`build/yuanhang-scope-error-detail-20261117.json`。原批次`565047c4d21849c2a5b975f370606209`、revision24930、next_index1303、pages1303、collected283888，截止2026-11-17，contract2/recent、完整证券边界、非强制全量。第1303索引对应下一证券002837.SZ；其另有重复或无序日期错误`3f4122538e3c4b5e9fc5c72f31329bad`，不纳入本次范围错误清理。

日线`ths-yuanhang-prices`同一旧范围，next_index4673、pages4673、collected46690、revision31684，原批次`cd8f17199da840f98eca97d4841f2004`，处于暂停且完整证券边界；若不处理，下次运行也会遇到同一范围检查。两项目均无活动轮次，已入队页的正式归档进度为complete，共享Stream为0。CLI的partial源于无法读取运行进程内隔离快照及无自动预览，不能用此诊断替代全部已入队页确认。

当前股票池5583只，摘要`8329eeb60d587258538f08c95f63c261244abf0e1730bc681fe351dd2fa9244c`。基于已有维护备份、当前目录及SQL年度/序列头的差异候选，枚举7个近期证券的128种成员组合，唯一得到与两个冻结断点SHA-256完全一致的旧名单：5582只，摘要`27bb85b74eac173f592c94ea6018aa7868ddd617f19f71f3c0273d25a5fefa97`，保存于`build/yuanhang-verified-previous-scope-20261117.json`。当前仅新增920319.BJ、无移出，该证券晚于两个已处理前缀。纯函数预检确认索引分别保持1303/4673，下一证券分别002837.SZ/688079.SH，原批次、页数、计数和截止日均可保留。

采用唯一既有维护入口`scripts/migrate_yuanhang_checkpoint.py --rebind-scope --previous-scope <已验证旧名单>`。先正常退出Empire，取得单实例锁、确认全局空队列并经CollectionState.page_status核对原批次所有已入队页成功归档，再dry-run及apply；原Hash和两份名单独占备份，提交比较cursor/revision及空队列，完成后回读。只更新两项目范围摘要及revision，保留业务数据及原批次；不修改运行时保护、保存策略或来源解析，不清空队列、不从头采集。恢复后正常打开桌面并验证普通续采越过范围检查；若随后出现来源字段或网络错误，分别保留，不冒充该问题已解决。

## 验证、执行及清理结果

独立13348测试实例身份、建库/读写/清理权限及Redis连通预检通过，复用既有测试实例，不关闭该实例。执行`tests/test_yuanhang_scope_recovery.py`、`tests/integration/test_yuanhang_scope_maintenance.py`、`tests/test_yuanhang_checkpoint.py`，55项通过，81.17秒；日志`build/yuanhang-scope-tests-20261117.log`。覆盖旧范围摘要、前缀插入拒绝、半证券拒绝、归档确认、备份回读、零业务DML、幂等及revision/队列竞争。

2026-11-17通过真实桌面Alt+F4正常退出原窗口，确认旧Electron窗口和后端退出；随后出现另行启动的新窗口（窗口ID33295158）。当时正式维护dry-run被既有单实例锁拒绝，未执行apply、未改写断点、未删除锁或强制结束进程。为避免并发桌面操作，请求用户确认短暂关闭新窗口的维护时段。[维护准备报告](yuanhang-scope-recovery-prepared-20261117.json)保存当时两条确切错误ID、新旧名单摘要、两项目计划变更、原策略和配置摘要；该历史准备报告保持prepared_not_applied，实际维护结果见下文。

## 2026-11-18正式维护与续采

用户回复“现在关闭并完成维护”后，重新核实股票池摘要、两个断点及索引均与准备时一致。正常退出新窗口和后端，退出后仍有1条其他项目有效消息；首次dry-run正确拒绝非空队列。取得正式单实例锁，仅启动既有pipeline.archive（没有启动采集器），将ths-cashflow这1条消息经正式归档成功处理，Stream由1降至0、归档错误0；报告`build/yuanhang-scope-drain-20261118.json`。没有手工XDEL、清空队列或丢弃业务消息。

两个项目dry-run均通过完整归档确认；随后使用既有维护入口分别apply成功。权息股本revision24930→24931、索引1303→1303；日线revision31684→31685、索引4673→4673。原Hash及两份名单独占备份在`build/yuanhang-{financial,prices}-scope-backup-20261118.json`，正式命令报告在对应`scope-apply-20261118.json`。[维护回读](yuanhang-scope-maintained-20261118.json)逐字段确认只更改scope_hash及revision，原批次、页数、累计条数、截止日均保留，任务保存策略和程序目录配置未变，维护结束Stream为0。日线仍保留原暂停状态，未额外启动整池实采。

从临时工作目录重新打开正式`dist/EmpireDesktop/Empire.exe`，实际可见桌面已连接；通过权息股本“立即采集→按已保存配置执行”普通续采，run_id为`1e51fddfdb1f42d98baecbeafed87b5e`，北京时间00:44:11开始，fresh=false、baseline_revision24931。原批次持续推进，已越过002837.SZ；进展诊断`build/yuanhang-financial-scope-progress-20261118.json`记录next_index1548、pages1548、collected321407，归档进度complete至1548页。随后按正式CollectionState.page_status再次确认至少1548页且该批次无待归档消息，当时确认页更高；清理快照索引1652。真实桌面末次观察为409/4280只股票、当前300237.SZ，仍在采集，窗口保持打开。此处只证明范围阻断恢复和部分续采归档，未宣称原冻结计划或全历史完成，也不将采集中全局其他项目的队列量当成本轮完成证明。

等待维护期间00:01:23另产生同类plan错误`b2250a50ff564efeb111073111d09a79`，续采诊断发现后按项目、阶段和完全相同的范围保护正文核实，并在清理前追加[精确登记](yuanhang-scope-errors-20261118.json)。修复依据为已有55项专项、生产维护逐字段回读、原批次实际推进及正式归档确认；通过RecordsPlugin.clear_errors仅删除该条及文首两条，共3条，逐ID回读不存在。其余11条错误全部保留，包括002837.SZ旧日期校验错误`3f4122538e3c4b5e9fc5c72f31329bad`及网络/节点错误；不据本次成功自动判定它们已修复。[精确清理结果](yuanhang-scope-cleanup-20261118.json)保存计数、保留ID及确认快照。

本轮仅执行既有显式维护路径，无运行时源码、表结构或客户端变更，不重新构建；没有生产业务数据删除、共享Redis清空或服务重启。独立13348实例未关闭。维护已经完成，正式权息股本采集继续运行。
