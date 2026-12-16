<!-- topic:数据库参考|Redis us_ai-minutes -->
<!-- summary:远航美东当日分钟价格和累计量额。 -->
<!-- group:Redis -->
# Redis us_ai-minutes

## 用途与归属

美股AI核心股行情（盘中）按美东日期保存当日分时。

## 结构与身份

`<namespace>:us_ai:minutes:<day>` 为 Hash，day 为 YYYY-MM-DD。observed_at 是 UTC 采样起点，rows 是按证券代码组织的 JSON，最多12只、每只391个点，依次为美东零点起分钟、价格、累计量和累计额。缺值保留 null。

## 读写与关联

完整证券集合按采样版本原子发布，拒绝旧轮次。预览按证券和日期回看，日终独立从远航拉取。

## 保留与恢复

写入后七天到期，读取不续期。Redis 重启后交易时段内重采当日，已过期日由日终归档查询。

## 维护与相关说明

见[远航美股AI核心股行情](help:远航美股AI核心股行情)。
