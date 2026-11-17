<!-- topic:数据库参考|MySQL etf_share_adjustment_event -->
<!-- summary:ETF计价区间、实施折算或内容绑定年度证明，明确精确参数、证据与恢复边界。 -->
<!-- group:MySQL -->
# MySQL etf_share_adjustment_event

## 用途与归属

etf_fundamentals拥有，固定来源ttjj，正式数据集etf.adjustment.range。保存管理人公告中的必要事实，不是运行日志；项目状态只在collection_state。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(9) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | ETF统一代码，六位代码加.SH或.SZ；不级联当前目录。 |
| `event_key` | `VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 证券内稳定事件身份，类型加生效日；同日无法区分的多条拒绝自动选取。 |
| `effective_date` | `DATE NOT NULL` | 折算实际生效日或现金除息日，不以公告日替代。 |
| `record_date` | `DATE NULL` | 来源明确的权益登记日；未可靠解析为NULL。 |
| `event_type` | `VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | split拆分、consolidation缩份、cash_dividend现金分红、unsupported未支持变动。 |
| `status` | `VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | implemented实施及快照已核实；unconfirmed不可纳入跨该事件区间估算，可保留已验证的实际参数。 |
| `ratio_new` | `DECIMAL(38,18) NULL` | 新份额比例分子，DECIMAL精确值；未知NULL，不用网页四位近似比率校正。 |
| `ratio_old` | `DECIMAL(38,18) NULL` | 旧份额比例分母，DECIMAL精确值；未知NULL。 |
| `pre_shares` | `DECIMAL(38,18) NULL` | 公告同一折算时点前总份额，不能当作前一交易日份额。 |
| `post_shares` | `DECIMAL(38,18) NULL` | 公告同一折算时点后总份额，与前数量成对，界定逐户舍入残差。 |
| `rounding_rule` | `VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | exact/ceiling/floor/nearest/unknown；未知规则不能用于折算。 |
| `snapshot_basis` | `VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | confirmed份额快照边界已确认；unknown保留事实但排除估算。 |
| `sequence` | `TINYINT UNSIGNED NOT NULL` | 同日严格事件次序0至31；来源不明不猜顺序。 |
| `notice_id` | `VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL` | 来源公告ID，现金分红发现记录可为空。 |
| `announced_date` | `DATE NULL` | 已核实证券归属的公告索引披露日，无历史精确公布时刻；现金分红发现表未给出时为NULL。 |
| `evidence_url` | `VARCHAR(2048) NOT NULL` | 按同一公告ID关联的PDF原文URL；现金分红为发现页面，最大2048字，临时文件不入库。 |
| `evidence_excerpt` | `TEXT NOT NULL` | 必要事实摘录，最多4096字；不保存完整成功响应。 |
| `document_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 完整页树逐页提取且未截断的实施正文SHA-256，不是PDF文件字节摘要；现金分红使用规范发现记录摘要。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 有效修订观测北京时间，相同内容不刷新业务行。 |

- `PRIMARY KEY (unified_code,event_key)`
- `KEY ix_etf_event_security_date (unified_code,effective_date,event_key)`
- `KEY ix_etf_event_date (effective_date,unified_code,event_key)`
- `CONSTRAINT ck_etf_event_code CHECK (unified_code REGEXP '^[0-9]{6}[.](SH|SZ)$')`
- `CONSTRAINT ck_etf_event_kind CHECK (event_type IN ('split','consolidation','cash_dividend','unsupported') AND status IN ('implemented','unconfirmed') AND snapshot_basis IN ('confirmed','unknown') AND sequence<=31)`
- `CONSTRAINT ck_etf_event_values CHECK ((ratio_new IS NULL OR ratio_new>0) AND (ratio_old IS NULL OR ratio_old>0) AND (pre_shares IS NULL OR pre_shares>0) AND (post_shares IS NULL OR post_shares>0) AND ((pre_shares IS NULL AND post_shares IS NULL) OR (pre_shares IS NOT NULL AND post_shares IS NOT NULL)) AND CHAR_LENGTH(evidence_excerpt) BETWEEN 1 AND 4096)`
- `CONSTRAINT ck_etf_event_implemented CHECK (status<>'implemented' OR (snapshot_basis='confirmed' AND (event_type='cash_dividend' OR (event_type IN ('split','consolidation') AND ratio_new IS NOT NULL AND ratio_old IS NOT NULL))))`

## 读写与关联

完整证券年度前缀经共享下载、Redis统一入队与归档，事实、正文证明、项目状态同事务提交。任务预览默认200最多500条；列表不投影长摘录，按需查详情。复盘批量关联份额、净值、有效计价与内容证明，无逐ETF SQL。

深市结果可在比例、实际前后数量及舍入通过验证后解释同次公告，仍保存unconfirmed/unknown，折算区间继续排除；不跨该事件的普通日期不因此整年排除。月内可复用这些已验证参数，不把缓存命中提升为快照确认。

## 保留与恢复

保留历史当前修订。相同内容零业务DML，迟到旧观察和缩短前缀不覆盖；完整单元撤回替换正文及对应计价依据。SQL提交后Redis失败安全重放并清队；缓存缺失回SQL。Redis丢失按SQL证明补缺，不重下全池历史。

## 维护与相关说明

已有库显式create_etf_adjustment_schema.py，仅新增三表；正常停机、队列零、实例及数据库锁、前后原业务核对。启动不迁移。修改SQL前停归档并失效受影响摘要及证明。[ETF折算与计价依据](help:ETF折算与计价依据)。
