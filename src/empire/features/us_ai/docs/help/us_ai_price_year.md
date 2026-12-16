<!-- topic:数据库参考|MySQL us_ai_price_year -->
<!-- summary:远航美股AI核心股的年度日期与内容证明。 -->
<!-- group:MySQL -->
# MySQL us_ai_price_year

## 用途与归属

固定来源 ths_yuanhang，数据集 yuanhang.us_ai.daily。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(20) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 远航原生市场标识加证券原码。 |
| `quote_year` | `SMALLINT UNSIGNED NOT NULL` | 覆盖的自然年。 |
| `origin_date` | `DATE NOT NULL` | 该品种最早取得的来源日期。 |
| `first_date` | `DATE NULL` | 本年已归档首日。 |
| `last_date` | `DATE NULL` | 本年已归档末日。 |
| `row_count` | `SMALLINT UNSIGNED NOT NULL` | 本年实际日K数。 |
| `key_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 有序日期集合 SHA-256。 |
| `content_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 有序规范业务行 SHA-256。 |
| `verified_through` | `DATE NOT NULL` | 已核验至的来源日期或完整年度边界。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 本年度变更版本的北京时间。 |

- `PRIMARY KEY (unified_code,quote_year)`
- `CONSTRAINT ck_us_ai_year CHECK (row_count<=366 AND YEAR(verified_through)=quote_year)`

## 读写与关联

事实与对应品种年度证明由统一归档器同事务提交；预览可按日期及股票代码或带原生市场前缀的证券键分页。

## 保留与恢复

持久保留，重复内容不改写事实。断点丢失后按年度覆盖补缺；旧版本不覆盖更新内容。

日线中的有效成交日期为分时补缺清单，分时另行归档。

## 维护与相关说明

两表通过独立维护入口创建。详见[远航美股AI核心股行情](help:远航美股AI核心股行情)。
