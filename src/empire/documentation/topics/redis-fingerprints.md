<!-- topic:数据库参考|Redis fingerprints -->
<!-- summary:业务内容摘要：查阅键名、内容、所有者与清理规则。 -->
<!-- group:Redis -->
# Redis fingerprints

## 用途与归属

业务内容摘要。统一归档器通过 FingerprintCache 独占管理；数据集声明业务身份/内容/版本，插件不能另建完整业务缓存。

## 结构与身份

键模板：`<namespace>:archive:fingerprints:v1:<dataset>:<source>`

类型：**Hash**。

field 为声明的业务键，value 为 JSON {hash, version}。dataset 是摘要命名空间（如 stocks），不是每个 Envelope 的原始 dataset 名；股票 source=current 共用目录证明。

股票较新版本的可信摘要可确认迟到批次已被替代。过期或损坏的摘要回到 SQL 核对，迟到内容不能替换当前摘要。

回购的eastmoney_repurchase_v1/eastmoney桶除数字方案编号外，末批声明一个coverage项，保存完整来源contract/count/digest的摘要和观测版本。它不是方案行或成员清单，不能由摘要反推历史成员；与方案共用原容量和期限。集合变化时须经SQL归档更新原集合证明，相同末页方案命中不能代替集合证明的比较；不增加旁路存储。

## 读写与关联

SQL 成功提交或确认同内容后才写；必须同时匹配 hash、合法版本和未过期 expiry 索引。命中免 MySQL（含 collection_state），不可信/缺失/损坏/过期回 SQL。SQL 拒绝旧版本不得缓存为当前。

## 保留与恢复

默认每数据集/来源最多 10000 键、最后成功确认后 7 天；容量与 TTL 由 archive 参数控制，Lua 原子维护 Hash/ZSET 并淘汰到期或最旧项。只存摘要/版本。

Empire Redis 采用纯内存模式。Redis 服务或电脑重启丢失本库内存值；只重启 Empire 且 Redis 仍运行不等于丢失。业务查询以 MySQL 为准，不能把本键当永久数据或备份。

ETF折算证据使用etf_adjustments_v1/ttjj桶，身份为统一证券:年度，规范内容含区间、计价依据、完整事件和索引摘要，版本为带时区观测时间。月内正文复用仅在SQL内容与有效摘要/版本/到期索引一致时补充确认时间，异常回SQL；共用依据变更/撤回失效该桶，重放仍执行失效标记。

## 维护与相关说明

实现归属：`pipeline/fingerprints.py`、`pipeline/archive.py`。查询诊断有界且脱敏；维护按确切项目/来源/ID执行，不清空共享 Redis。

[存储与归档规则](help:存储与归档规则)、[数据库职责与查阅](help:数据库职责与查阅)

资本范围准备先逐证券核对SQL完整单元的键和内容，再读取相同单元摘要补充时效；停复牌只对SQL已连续覆盖的同月范围读取精确checked_dates摘要。只读peek不刷新TTL、不清消息，缺失/损坏/过期/超前回SQL；不扩展范围或以时间掩盖集合缺口。

2026-10-29：远航财务摘要使用独立 `ths_yuanhang:financial` 来源桶，行情继续使用原桶。每桶独立容量，过期规则不变；显式迁移保留原索引到期时间，不刷新证明有效期。

通达信财报解读与解禁的维护规划，仅在单元指纹与SQL保存的fingerprint_hash匹配时补充实际确认时间；清单时间不代替单元时间。分红带periods的最终清单不进入指纹快径，逐报告期核验时间通过原归档器写入collection_state一行；证券业务仍使用原指纹，观测时间不加入业务内容摘要。
