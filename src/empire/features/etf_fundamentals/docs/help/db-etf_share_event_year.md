<!-- topic:数据库参考|MySQL etf_share_event_year -->
<!-- summary:ETF计价区间、实施折算或内容绑定年度证明，明确精确参数、证据与恢复边界。 -->
<!-- group:MySQL -->
# MySQL etf_share_event_year

## 用途与归属

etf_fundamentals拥有，固定来源ttjj，正式数据集etf.adjustment.range。保存管理人公告中的必要事实，不是运行日志；项目状态只在collection_state。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(9) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | ETF统一代码，六位代码加.SH或.SZ；不级联当前目录。 |
| `event_year` | `SMALLINT UNSIGNED NOT NULL` | 事件正文所属自然年，2004至2100。 |
| `verified_from` | `DATE NOT NULL` | 已完整核验年度前缀起日，2004年从12月30日起。 |
| `verified_through` | `DATE NOT NULL` | 已核验前缀截止日，与事件内容同事务提交。 |
| `row_count` | `SMALLINT UNSIGNED NOT NULL` | 该证券年度当前事件数，最多1000，不是仅最大日期完成标志。 |
| `key_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 按日期和事件身份排序后的完整键集合SHA-256。 |
| `content_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 完整规范事件列表SHA-256，含证据、精确参数及状态。 |
| `index_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 完整分红拆分发现表及必要公告索引规范集合SHA-256。 |
| `index_count` | `SMALLINT UNSIGNED NOT NULL` | 本单元公告索引记录数，最多10000。 |
| `unresolved_count` | `SMALLINT UNSIGNED NOT NULL` | 范围内尚未解释的份额变动公告数，非0则不具备无事件证明。 |
| `contract_version` | `SMALLINT UNSIGNED NOT NULL` | 规范契约版本，当前1；变更后须显式重建覆盖证明。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 有效修订观测北京时间，相同内容不刷新业务行。 |

- `PRIMARY KEY (unified_code,event_year)`
- `CONSTRAINT ck_etf_event_year_code CHECK (unified_code REGEXP '^[0-9]{6}[.](SH|SZ)$')`
- `CONSTRAINT ck_etf_event_year_range CHECK (event_year BETWEEN 2004 AND 2100 AND YEAR(verified_from)=event_year AND YEAR(verified_through)=event_year AND verified_from<=verified_through AND row_count<=1000 AND index_count<=10000 AND unresolved_count<=index_count AND contract_version=1)`

## 读写与关联

完整证券年度前缀经共享下载、Redis统一入队与归档，事实、正文证明、项目状态同事务提交。任务预览默认200最多500条；列表不投影长摘录，按需查详情。复盘批量关联份额、净值、有效计价与内容证明，无逐ETF SQL。

已验证实际比例、前后数量和舍入的结果可解释对应公告，减少unresolved_count，即使其深市快照仍为unknown；是否允许跨事件计算继续逐事件判断。纯“代理买卖替代证券折算汇率”公告不计份额变动，混合或未知事件仍保留待核。修复旧缺项须重新采集完整证券年度，不直接改本表计数。

## 保留与恢复

保留历史当前修订。相同内容零业务DML，迟到旧观察和缩短前缀不覆盖；完整单元撤回替换正文及对应计价依据。SQL提交后Redis失败安全重放并清队；缓存缺失回SQL。Redis丢失按SQL证明补缺，不重下全池历史。

## 维护与相关说明

已有库显式create_etf_adjustment_schema.py，仅新增三表；正常停机、队列零、实例及数据库锁、前后原业务核对。启动不迁移。修改SQL前停归档并失效受影响摘要及证明。[ETF折算与计价依据](help:ETF折算与计价依据)。
