# 采购计划失败通知数据源决策

状态 `APPROVED`，范围为负责人确认的 `lingxing / purchasePlanList / primary` V2 试点及合成验证。非生产飞书环境、真实迁移和外发启用另按授权核验。

| 数据 | 权威来源 | 边界 |
| --- | --- | --- |
| 同步失败 | `gov_integration_sync_runs` | 读取已提交的 `failed` 终态、运行 UUID、完成时刻与绑定的任务配置 UUID |
| 配置归属 | `gov_integration_sync_configs` 和 `gov_integration_interfaces` | 同时锁定领星采购计划接口和 `primary`，以部署方指定的配置 UUID 精确选取一个任务 |
| 目标群 | 试点部署白名单与规则配置 | 单飞书应用群，两个来源必须一致 |
| 规则条件 | 通知规则草稿的指定版本 | 试点只评估已登记的 `job_type=purchasePlanList` |
| 通知投递 | `ops_notification_pilot` 与 `ops_notification_deliveries` | 指定版本在启用后生效；记录来源、收件范围、尝试次数、飞书回执和状态 |

候选的可选字段没有获批映射。消息使用固定白名单文本，可追溯到运行 UUID，系统不发送源响应、库存、财务字段或供应商错误正文。人工试发走相同出站管道，单独记合成试发标识。
