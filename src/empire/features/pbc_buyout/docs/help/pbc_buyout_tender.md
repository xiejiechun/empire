<!-- topic:数据库参考|MySQL pbc_buyout_tender -->
<!-- summary:每个公告编号、期限月数组合保存一笔现行招标计划与到期依据。 -->
<!-- group:MySQL -->
# MySQL pbc_buyout_tender

## 用途与归属

固定来源 pbc，数据集 pbc.buyout_tender。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `notice_id` | `VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 公告年份和期号，与期限月数组成主键。 |
| `notice_url` | `VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 栏目下的原文地址。 |
| `published_on` | `DATE NOT NULL` | 央行公告落款日。 |
| `operation_on` | `DATE NOT NULL` | 公告拟操作日。 |
| `amount_yi` | `DECIMAL(18,6) NOT NULL` | 计划金额，亿元。 |
| `term_months` | `SMALLINT UNSIGNED NOT NULL` | 公告期限月数。 |
| `term_days` | `SMALLINT UNSIGNED NOT NULL` | 公告期限天数。 |
| `nominal_due_on` | `DATE NOT NULL` | 拟操作日加公告期限天数。 |
| `announced_due_on` | `DATE NULL` | 正文明示到期日，未知留空。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 有效版本的北京时间。 |

- `PRIMARY KEY (notice_id,term_months)`
- `KEY ix_operation (operation_on,notice_id)`
- `KEY ix_nominal_due (nominal_due_on,notice_id)`

## 读写与关联

归档前再次计算名义日期；按操作日区间和公告号查询。公告明示日期与计算冲突时停止处理。

## 保留与恢复

长期保存当前版本；相同数据免改写。断点丢失后核对栏目与库内编号集合。

## 维护与相关说明

显式维护建表。见[央行买断式逆回购招标公告](help:央行买断式逆回购招标公告)。
