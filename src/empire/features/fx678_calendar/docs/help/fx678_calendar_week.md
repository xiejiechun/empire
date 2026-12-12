<!-- topic:数据库参考|MySQL fx678_calendar_week -->
<!-- summary:汇通财经周历的归档与区间查询。 -->
<!-- group:MySQL -->
# MySQL fx678_calendar_week

## 用途与归属

固定来源 fx678，数据集 fx678.calendar_week。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `week_start` | `DATE NOT NULL` | 来源周的周一。 |
| `row_count` | `SMALLINT NOT NULL` | 当前有效行数，零表示已验证空周。 |
| `content_hash` | `CHAR(64) NOT NULL` | 按周次、来源行序核对的内容 SHA-256。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 该周有效归档版本的北京时间。 |

- `PRIMARY KEY (week_start)`

## 读写与关联

同一事务确认周摘要和明细。查询仅返回当前周有效行数内的明细。

## 保留与恢复

保留各周经核实的现行数据。断点丢失时按行号范围和有效行数核对周集合，定位周缺口，旧版本不能覆盖新版本。

## 维护与相关说明

[全球财经周历](help:全球财经周历)
