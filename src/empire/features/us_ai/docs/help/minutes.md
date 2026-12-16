<!-- topic:数据库参考|MySQL us_ai_minute_day -->
<!-- summary:远航美股每证券日的分钟价格和累计量额。 -->
<!-- group:MySQL -->
# MySQL us_ai_minute_day

## 用途与归属

固定来源 ths_yuanhang，数据集 yuanhang.us_ai.minutes，任务 ths-us-ai-minutes。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(20) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 原生市场与股票代码，FB 历史统一归入 UNQQMETA。 |
| `trade_date` | `DATE NOT NULL` | 美东交易日。 |
| `frame_count` | `SMALLINT UNSIGNED NOT NULL` | 连续分时点数，391。 |
| `content_hash` | `BINARY(32) NOT NULL` | 解压后规范序列的 SHA-256。 |
| `frames` | `MEDIUMBLOB NOT NULL` | zlib 压缩，解压至多 48 KiB。每点为美东零点起分钟、价格、累计量、累计额，数值用十进制文本，来源缺值保留 null，点数统计时间标签。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 本轮请求起点，北京时间。 |

- `PRIMARY KEY (unified_code,trade_date)`
- `KEY ix_us_ai_minute_date (trade_date,unified_code)`

## 读写与关联

按日K中有成交的证券日补缺。主键读取单日并验摘要，按日期索引分页概览。

## 保留与恢复

海外链按已确定的美东交易日和证券键批量读取分时，复盘与前瞻各最多 12 个证券日。校验完整分钟块后计算尾盘走势。

长期保留，相同内容免写，拒绝旧响应。Redis丢失按日K查缺并复核最近两日。

## 维护与相关说明

停机清队后通过 scripts/create_us_ai_minute_schema.py 显式建表。见[远航美股AI核心股行情](help:远航美股AI核心股行情)。
