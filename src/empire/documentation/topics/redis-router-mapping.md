<!-- topic:数据库参考|Redis router-mapping -->
<!-- summary:外部代理设备映射：查阅键名、内容、所有者与清理规则。 -->
<!-- group:Redis -->
# Redis router-mapping

## 用途与归属

外部代理设备映射。RouterProxy 拥有发布和删除；Empire ProxyPool 只读，禁止更改生产者 key。

## 结构与身份

键模板：`routerproxy:proxies:by-code`

类型：**Hash（外部只读）**。

只读目录 `routerproxy:proxies:by-code` 的 Hash 字段须与 JSON 中的 `code` 一致。每台设备按 `centerId` 选择共享密钥，以 `code` 为账号连接 `collector.host` 和 `collector.port`。所有发布有效入口且已配置中心密钥的在线设备均可参与调度，只使用 `collector.protocols` 声明的协议；仅发布 HTTP 的设备失败时进入冷却。入口撤下或协议变化在分配前复核。“采集出口”列出未参与调度的节点及原因。新连接使用当前三分钟时间槽计算 HMAC-SHA256 密码。分配前原子核对设备映射与有效期，按 `exitIp` 共享站点许可，缺失时按设备编号限速。

## 读写与关联

完整目录最多 5000 项，Hash 的字段和值合计最多 8 MiB；单条 JSON 超过 4 KiB 作为无效项处理。超界明确提示，不静默截断或改写目录；旧完整快照中的候选仍须逐次核实映射和租约，没有可用候选时不会把超界当作空目录偷偷直连。每站以独立出口 IP 建立就绪/定时索引，同 IP 多设备仍只取得一个在途槽，绑定身份单独等待其设备。

## 保留与恢复

Hash 不由 Empire 设置 TTL；失效设备由 RouterProxy 移出，恢复后重新发布。Empire 不建额外主动健康探测；异常格式只输出脱敏诊断。

Empire Redis 采用纯内存模式。Redis 服务或电脑重启丢失本库内存值；只重启 Empire 且 Redis 仍运行不等于丢失。业务查询以 MySQL 为准，不能把本键当永久数据或备份。

## 维护与相关说明

实现归属：`infra/proxy_pool.py`。查询诊断有界且脱敏；维护按确切项目/来源/ID执行，不清空共享 Redis。

[数据库职责与查阅](help:数据库职责与查阅)
