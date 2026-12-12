<!-- topic:数据库参考|MySQL repo_daily_price -->
<!-- summary:远航国债逆回购的结构化日线事实。 -->
<!-- group:MySQL -->
# MySQL repo_daily_price

## 用途与归属

固定来源 ths_yuanhang，数据集 yuanhang.repo_market.daily。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(20) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 六位代码加沪深市场后缀。 |
| `trade_date` | `DATE NOT NULL` | 来源日 K 日期。 |
| `open` | `DECIMAL(28,10) NULL` | 来源开盘年化利率（%）。 |
| `high` | `DECIMAL(28,10) NULL` | 来源最高年化利率（%）。 |
| `low` | `DECIMAL(28,10) NULL` | 来源最低年化利率（%）。 |
| `close` | `DECIMAL(28,10) NULL` | 原生日K收盘年化利率（%），字段11。 |
| `volume` | `DECIMAL(28,10) NULL` | 来源成交量，可空。 |
| `amount` | `DECIMAL(28,10) NULL` | 来源成交额，可空。 |

- `PRIMARY KEY (unified_code,trade_date)`
- `KEY ix_repo_market_date (trade_date,unified_code)`

## 读写与关联

事实与对应品种年度证明由统一归档器同事务提交；预览可按日期及原生代码分页。

## 保留与恢复

持久保留，重复内容不改写事实。断点丢失后按年度覆盖补缺；旧版本不覆盖更新内容。

## 维护与相关说明

两表通过独立维护入口创建。详见[远航国债逆回购行情](help:远航国债逆回购行情)。
