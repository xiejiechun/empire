<!-- topic:数据库参考|Redis stocks-result -->
<!-- summary:股票最近归档结果：查阅键名、内容、所有者与清理规则。 -->
<!-- group:Redis -->
# Redis stocks-result

## 用途与归属

股票最近归档结果。股票数据集声明 key，统一归档器写最近结果，ArchiveConfirmation 读取。按 sina/ths 来源分别保存结果，SQL 股票目录仍只有一份。

## 结构与身份

键模板：`<namespace>:stocks:result:<source>`

类型：**String / JSON**。

snapshot_id、status、row_count、expected_count、error_text、finished_at、started_at。complete 表示已核验，invalid 表示批次无效，superseded 表示已被较新目录替代。替代回执的数量取原批次声明数，实际写入为零。

## 读写与关联

回执写入失败时，统一归档器对同版本的已确认整份快照补写结果，再按消息 ID 清队。

仅在本任务的完成断点仍指向该批时写入替代回执。确认端核对批次、开始时间、数量以及本轮已清队。回执损坏时，归档器按统一摘要或 SQL 版本重新判断，未完成的分页继续保留。

确认股票整轮状态时与 committed、SQL 状态和待归档消息共同判断。这个结果不是授权跳过 SQL 或清队的内容证明。

## 保留与恢复

无 TTL，每来源最近一条；错误结果不能覆盖股票正式业务内容。Redis 丢失后不能恢复所有最近核验时间。

Empire Redis 采用纯内存模式。Redis 服务或电脑重启丢失本库内存值；只重启 Empire 且 Redis 仍运行不等于丢失。业务查询以 MySQL 为准，不能把本键当永久数据或备份。

## 维护与相关说明

实现归属：`features/stocks/dataset.py`、`pipeline/archive_aggregate.py`、`infra/archive_confirmation.py`。查询诊断有界且脱敏；维护按确切项目/来源/ID执行，不清空共享 Redis。

[股票列表](help:股票列表)、[数据库职责与查阅](help:数据库职责与查阅)
