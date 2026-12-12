<!-- topic:数据库参考|MySQL fx678_calendar_event -->
<!-- summary:汇通财经周历的归档与区间查询。 -->
<!-- group:MySQL -->
# MySQL fx678_calendar_event

## 用途与归属

固定来源 fx678，数据集 fx678.calendar_week。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `week_start` | `DATE NOT NULL` | 来源周的周一。 |
| `row_no` | `SMALLINT NOT NULL` | 栏目及来源顺序中的行号。 |
| `row_hash` | `CHAR(64) NOT NULL` | 行内容 SHA-256。 |
| `category` | `VARCHAR(8) NOT NULL` | data 指标、event 大事、holiday 假期。 |
| `event_date` | `DATE NULL` | 周报明确标注的日期，假期为空。 |
| `clock` | `VARCHAR(60) NULL` | 北京时间或源站时间文字。 |
| `region` | `VARCHAR(120) NULL` | 来源国家或地区。 |
| `title` | `TEXT NULL` | 指标名称或事件原文。 |
| `period` | `VARCHAR(255) NULL` | 来源报告期。 |
| `unit` | `VARCHAR(100) NULL` | 指标单位。 |
| `indicator_id` | `VARCHAR(40) NULL` | 源站指标详情编号。 |
| `importance` | `SMALLINT NULL` | 来源重要性标记。 |
| `previous` | `VARCHAR(255) NULL` | 来源前值。 |
| `unrevised` | `VARCHAR(255) NULL` | 修正之前的前值。 |
| `forecast` | `VARCHAR(255) NULL` | 预期值。 |
| `actual` | `VARCHAR(255) NULL` | 公布值。 |
| `location` | `VARCHAR(512) NULL` | 大事或假期地点。 |

- `PRIMARY KEY (week_start,row_no)`
- `KEY ix_fx678_date (event_date,region,indicator_id)`

## 读写与关联

同一事务确认周摘要和明细。查询仅返回当前周有效行数内的明细。

## 保留与恢复

保留各周经核实的现行数据。断点丢失时按行号范围和有效行数核对周集合，定位周缺口，旧版本不能覆盖新版本。

## 维护与相关说明

[全球财经周历](help:全球财经周历)
