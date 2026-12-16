<!-- topic:数据库参考|MySQL us_ai_daily_price -->
<!-- summary:远航美股AI核心股的结构化日线事实。 -->
<!-- group:MySQL -->
# MySQL us_ai_daily_price

## 用途与归属

固定来源 ths_yuanhang，数据集 yuanhang.us_ai.daily。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(20) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 远航原生市场标识加证券原码。 |
| `trade_date` | `DATE NOT NULL` | 来源日 K 日期。 |
| `open` | `DECIMAL(28,10) NULL` | 来源开盘价。 |
| `high` | `DECIMAL(28,10) NULL` | 来源最高价。 |
| `low` | `DECIMAL(28,10) NULL` | 来源最低价。 |
| `close` | `DECIMAL(28,10) NULL` | 原生日K收盘价，字段11。 |
| `volume` | `DECIMAL(28,10) NULL` | 来源成交量，可空。 |
| `amount` | `DECIMAL(28,10) NULL` | 来源成交额，可空。 |

- `PRIMARY KEY (unified_code,trade_date)`
- `KEY ix_us_ai_date (trade_date,unified_code)`

## 读写与关联

远航个别日线出现最高价低于最低价，或开盘、收盘超出当日高低区间。归档保留来源数值，任务预览在出现该记录的页上提示证券和日期；使用日内区间做分析时须单独处理。

事实与对应品种年度证明由统一归档器同事务提交；预览可按日期及原生代码分页。

## 保留与恢复

持久保留，重复内容不改写事实。断点丢失后按年度覆盖补缺；旧版本不覆盖更新内容。

日线中的有效成交日期为分时补缺清单，分时另行归档。

## 维护与相关说明

两表通过独立维护入口创建。详见[远航美股AI核心股行情](help:远航美股AI核心股行情)。
