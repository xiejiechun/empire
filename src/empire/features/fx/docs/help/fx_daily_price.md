<!-- topic:数据库参考|MySQL fx_daily_price -->
<!-- summary:同花顺汇率结构化日K线事实，按品种及来源日期组织，不保存实时采样。 -->
<!-- group:MySQL -->
# MySQL fx_daily_price

## 用途与归属

固定来源ths，数据集fx.price.year，所有者fx业务包；实时任务只有volatile准入归属，不能写本表。每行是品种乘来源日线日期的OHLC事实。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(10) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 固定十二品种标识加.FX；与股票身份分离。 |
| `trade_date` | `DATE NOT NULL` | 来源日K线日期标签，仅接收保守截止前日期。 |
| `open` | `DECIMAL(20,10) NOT NULL` | 远航版外汇日 K 字段 7，开盘，按品种报价单位。 |
| `high` | `DECIMAL(20,10) NOT NULL` | 远航版外汇日 K 字段 8，最高，按品种报价单位。 |
| `low` | `DECIMAL(20,10) NOT NULL` | 远航版外汇日 K 字段 9，最低，按品种报价单位。 |
| `close` | `DECIMAL(20,10) NOT NULL` | 远航版外汇日 K 字段 11，收盘，按品种报价单位。 |

- `PRIMARY KEY (unified_code,trade_date)`
- `KEY ix_fx_date_code (trade_date,unified_code)`
- `CONSTRAINT ck_fx_positive CHECK (open>0 AND high>0 AND low>0 AND close>0)`

所有字段NOT NULL，无隐式业务默认；价格为正DECIMAL(20,10)，不舍入或补零。主键支持品种日期/年份查询；明细另有日期品种索引支持全品种日期范围，不外键到股票名录。

## 读写与关联

全部品种从远航版原生外汇日K校验身份、价格和日期后，通过统一归档写入。日常续采合并请求窗口内已核验日期，完整回查保留来源本次未覆盖的既有事实。既有请求期内的日期缺失会阻断该品种，其他品种继续。没有变动的事实及证明不产生业务写入；较早的版本不能覆盖更新版本，提交后的重放可安全清队。

查询使用 fx.daily.query，每页最多500行，年度核验最多366行。观察日历使用同一正式查询，异常OHLC关系在分析视图为缺值。

## 保留与恢复

MySQL长期保留来源历史，不按分钟保存。Redis丢失依年度证明及近期日期恢复；证明缺失/规范失配/近期日期集合消失触发完整年重取。详细审计需核对全年正文与摘要，不能仅以行数判断完整。较早历史修订经显式重新采集发现。

## 维护与相关说明

新增表仅用显式create_fx_schema维护入口，正常停机、队列清零、独占维护及前后其他业务核对；启动不建表。手工改SQL须停止归档、失效相关摘要和覆盖证明，不直接清Redis队列。用户入口见[同花顺汇率行情](help:同花顺汇率行情)。
