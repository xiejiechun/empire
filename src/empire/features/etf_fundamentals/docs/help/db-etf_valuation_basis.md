<!-- topic:数据库参考|MySQL etf_valuation_basis -->
<!-- summary:ETF计价区间、实施折算或内容绑定年度证明，明确精确参数、证据与恢复边界。 -->
<!-- group:MySQL -->
# MySQL etf_valuation_basis

## 用途与归属

etf_fundamentals拥有，固定来源ttjj，正式数据集etf.adjustment.range。保存管理人公告中的必要事实，不是运行日志；项目状态只在collection_state。

## 结构与身份

| 字段 | SQL 声明 | 含义 |
| --- | --- | --- |
| `unified_code` | `VARCHAR(9) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | ETF统一代码，六位代码加.SH或.SZ；不级联当前目录。 |
| `valid_from` | `DATE NOT NULL` | 依据可用区间起日，采用已核验合同公告日期；不向更早历史外推。 |
| `valid_to` | `DATE NULL` | 下版合同前一日；未知下一版时NULL，撤回或不适用新合同关闭旧区间。 |
| `currency` | `CHAR(3) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 已核验人民币净值CNY；外币或未核实不产生本表依据。 |
| `nav_basis_shares` | `DECIMAL(38,18) NOT NULL` | 净值对应份额基数，当前可验证人民币每份为1。 |
| `notice_id` | `VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 来源公告ID，现金分红发现记录可为空。 |
| `announced_date` | `DATE NOT NULL` | 已核实证券归属的公告索引披露日；没有历史精确公布时刻，不按PDF印刷日期推断。 |
| `evidence_url` | `VARCHAR(2048) NOT NULL` | 按同一公告ID关联的来源PDF原文URL，最大2048字；临时文件不入库。 |
| `evidence_excerpt` | `TEXT NOT NULL` | 必要事实摘录，最多4096字；不保存完整成功响应。 |
| `document_hash` | `CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL` | 完整页树逐页提取且未截断的计价依据文本SHA-256，不是PDF文件字节摘要；不按声明Count截断正文。 |
| `version_observed_at` | `DATETIME(6) NOT NULL` | 有效修订观测北京时间，相同内容不刷新业务行。 |

- `PRIMARY KEY (unified_code,valid_from)`
- `KEY ix_etf_basis_date (valid_from,unified_code)`
- `CONSTRAINT ck_etf_basis_code CHECK (unified_code REGEXP '^[0-9]{6}[.](SH|SZ)$')`
- `CONSTRAINT ck_etf_basis_values CHECK (currency='CNY' AND nav_basis_shares>0 AND (valid_to IS NULL OR valid_to>=valid_from) AND CHAR_LENGTH(evidence_excerpt) BETWEEN 1 AND 4096)`

## 读写与关联

完整证券年度前缀经共享下载、Redis统一入队与归档，事实、正文证明、项目状态同事务提交。任务预览默认200最多500条；列表不投影长摘录，按需查详情。复盘批量关联份额、净值、有效计价与内容证明，无逐ETF SQL。

明确“以人民币为记账本位币”的合同会计条款与每份净值定义共同形成依据；其他币种份额、缺单位定义或被页眉打断的关键文字不自动补齐，也不改写etf_daily_nav.currency。

## 保留与恢复

保留历史当前修订。相同内容零业务DML，迟到旧观察和缩短前缀不覆盖；完整单元撤回替换正文及对应计价依据。SQL提交后Redis失败安全重放并清队；缓存缺失回SQL。Redis丢失按SQL证明补缺，不重下全池历史。

## 维护与相关说明

已有库显式create_etf_adjustment_schema.py，仅新增三表；正常停机、队列零、实例及数据库锁、前后原业务核对。启动不迁移。修改SQL前停归档并失效受影响摘要及证明。[ETF折算与计价依据](help:ETF折算与计价依据)。
