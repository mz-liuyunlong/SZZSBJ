# ADS P0 来源与通道决策 · 2026-12-28

基于 origin/main 6d5ff2bb。沿用八店广告账户美元口径、正式店铺映射与来源权限。替代上一版仅随人工导入同步日志的提案。READY_FOR_PRP。负责人已确认私有通道与隔离开发边界，生产启用另行批准。

| 对象 | 唯一权威 | Windows 职责 |
|---|---|---|
| 每日运行、目标店、排期与租约 | 任务中心 gov_integration_sync_configs、runs 和 gov_ads_billing_attempts | 只领已授权、未过期任务，不生成本地日程 |
| 队列 | 既有 Redis，新建 ADS 专用命名空间的 Streams，服务侧由现有 Celery 定时与执行进程收发 | 专机仅消费任务流，写事件及结果流，读回执流 |
| 采集状态、耗时与异常 | 专机按 run_id、尝试和序号提交枚举事件，服务端核验后写 gov_integration_sync_run_events.safe_details | 日期重叠、跨段去重、完整性与原始金额校验。只调用 observe 的单店只读流程 |
| 账单、活动 | 广告主交易与详情，既有 fact_ads_billing_invoices 和 items 为系统已发布事实 | 首轮按店回传允许字段的完整快照，不下载 PDF，不发送原始响应 |
| 已入库、新增、变更、未变、总额 | 生产事务与 gov_ads_billing_attempts.receipt | 收到服务端成功回执才更新正式缓存，不能自报生产成功 |

不把生产 Redis 暴露在公网。建议用专用受限 SSH 转发或既有私网安全通道，专机不持有管理员、通用 Redis 或数据库凭据。按设备、方向及键前缀限制 Redis ACL，禁用跨库与通用 Celery 命令。独立设备认证，配置用既有受管机制，凭据不进代码、日志或命令行。传输和存储限期，流只作短暂交付，禁用不可信对象反序列化。未具备私有通道和最小权限凭据前不接生产。

账单和日志走同一运行编号。保持 primary、Walmart、编码唯一匹配正式数字店铺 ID、八店 ADVERTISERS 绑定及 USD。店铺来源 ads:编码，网页沿用 integrations:read 与后端来源权限，账单详情沿用页面和店铺权限。平台业务日洛杉矶，展示台北，运行时间 UTC。只写任务治理层和既有 ADS 事实层，不更改财务口径、不回填旧日志。
