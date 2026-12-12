<!-- topic:数据库参考|MySQL fx_price_year -->
<!-- summary:同花顺汇率完整年度覆盖证明，按品种及来源日期组织，不保存实时采样。 -->
<!-- group:MySQL -->
# MySQL fx_price_year

## 用途与归属

固定来源ths，数据集fx.price.year，所有者fx业务包；实时任务只有volatile准入归属，不能写本表。每行是品种乘年份完整性证明，与事实及collection_state同事务。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(10) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 固定十二品种标识加.FX；与股票身份分离。 |
| `quote_year` | `SMALLINT UNSIGNED NOT NULL` | 远航日K日期所属年份，1900至2100。 |
| `source_count` | `SMALLINT UNSIGNED NOT NULL` | 由远航完整年份或已归档年度与本次核验日期集合合并确认的条数。 |
| `row_count` | `SMALLINT UNSIGNED NOT NULL` | 事务后完整年度事实条数，必须等于source_count。 |
| `first_date` | `DATE NOT NULL` | 完整年度最早实际来源日期。 |
| `last_date` | `DATE NOT NULL` | 完整年度最晚实际来源日期。 |
| `content_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 完整年度规范日期和OHLC的SHA-256，不包含观测时间。 |
| `contract_version` | `SMALLINT UNSIGNED NOT NULL` | 完整性证明规范版本，当前固定1。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 实际变更内容的观察版本，北京时间；重复确认不刷新。 |

- `PRIMARY KEY (unified_code,quote_year)`
- `CONSTRAINT ck_fx_year_count CHECK (source_count>=1 AND source_count<=366 AND row_count=source_count)`
- `CONSTRAINT ck_fx_year_range CHECK (quote_year>=1900 AND quote_year<=2100 AND first_date<=last_date AND contract_version=1)`

所有字段NOT NULL，无隐式业务默认；价格为正DECIMAL(20,10)，不舍入或补零。主键支持品种日期/年份查询；明细另有日期品种索引支持全品种日期范围，不外键到股票名录。

## 读写与关联

唯一写入路径为 fx.dataset 经统一入队和归档。每品种按远航图表日期分年，完整响应的年度条数取实际有效日期数；近期使用 SQL 既有年度日期与本轮窗口合并，拒绝丢失既有日期。未重核历史继续保留，首轮来源切换不清空年度证明。查询使用 fx.daily.query，可通过 history 核对最多366条日期和OHLC。相同内容不刷新业务版本，旧消息不覆盖新版本。

## 保留与恢复

远航日K暂无数据或丢失已归档日期时保留该品种证明，继续其他品种。下一轮从最早缺口继续，等待本轮所有有效消息归档后才报告实际完成范围。

MySQL长期保留来源历史，不按分钟保存。Redis丢失依年度证明及近期日期恢复；证明缺失/规范失配/近期日期集合消失触发完整年重取。详细审计需核对全年正文与摘要，不能仅以行数判断完整。较早历史修订经显式重新采集发现。

## 维护与相关说明

新增表仅用显式create_fx_schema维护入口，正常停机、队列清零、独占维护及前后其他业务核对；启动不建表。手工改SQL须停止归档、失效相关摘要和覆盖证明，不直接清Redis队列。用户入口见[同花顺汇率行情](help:同花顺汇率行情)。
