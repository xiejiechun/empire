<!-- topic:数据库参考|MySQL yuanhang_level1_day -->
<!-- summary:沪深北每个证券交易日的五档帧和竞价计数。 -->
<!-- group:MySQL -->
# MySQL yuanhang_level1_day

## 用途与归属

固定来源 ths_yuanhang，数据集 yuanhang.level1.day，每股每个交易日一个来源回放块。需要开盘竞价的查询应筛选 opening_count 大于零的记录。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(9) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 证券代码及市场后缀。 |
| `trade_date` | `DATE NOT NULL` | 来源交易日。 |
| `frame_count` | `SMALLINT UNSIGNED NOT NULL` | 总帧数。 |
| `opening_count` | `SMALLINT UNSIGNED NOT NULL` | 开盘集合竞价帧数。零表示来源从上午连续竞价开始回放，开盘竞价待补查。 |
| `closing_count` | `SMALLINT UNSIGNED NOT NULL` | 收盘集合竞价帧数。 |
| `first_second` | `INT UNSIGNED NOT NULL` | 首帧距北京时间零点的秒数。 |
| `last_second` | `INT UNSIGNED NOT NULL` | 末帧距北京时间零点的秒数。 |
| `content_hash` | `BINARY(32) NOT NULL` | 规范帧序列的 SHA-256 摘要。 |
| `frames` | `MEDIUMBLOB NOT NULL` | L1A1 定点列式压缩块，单日小于一万帧、至多 1 MiB。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 请求起点，北京时间。 |

- `PRIMARY KEY (unified_code,trade_date)`
- `KEY ix_yuanhang_level1_date (trade_date,unified_code)`
- `CONSTRAINT ck_yuanhang_level1 CHECK (frame_count<10000 AND opening_count+closing_count<frame_count AND first_second<=last_second AND last_second<86400)`

## 读写与关联

末帧累计量额和价格与日线核对后通过统一归档器写入。北交所若有盘后成交，回放块保留盘后更新及其真实时间。按交易时点回测时须按帧时间截取。日期索引支持跨证券概览，明细按主键读取、验摘要并分页解码。

当回放从上午连续竞价开始，首帧成交量与累计量无法核齐的证券日只登记来源缺口。运行页的单日归档覆盖按交易日和证券代码关联有成交日线与本表，统计已有回放的股票占比，包含 opening_count 为零的已存记录。

## 保留与恢复

持久保留，重复块免写，旧观测不覆盖新内容。Redis 丢失后按日线证券日与本表差集及开盘竞价零帧记录重建计划。缺少开盘竞价的回放不能覆盖已含开盘竞价的记录。

## 维护与相关说明

正常停机清队后通过 scripts/create_yuanhang_level1_schema.py 显式建表。见[远航A股五档回放](help:远航A股五档回放)。
