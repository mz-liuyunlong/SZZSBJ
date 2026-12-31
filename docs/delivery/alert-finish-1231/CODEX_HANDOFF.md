# 三条告警的使用与交接

本轮在 `codex/alert-finish-1231` 进行本地开发，沿用上一阶段审批工作台的未提交改动。未发布。REPORT-01、02 继续暂缓。没有新增页面、API、权限或数据库迁移。

## 收到提醒后怎么处理

时间均为北京时间。三条规则按负责人发红色卡片，找不到负责人时转张清宇。

| 告警 | 检查时间 | 处理方式 |
| --- | --- | --- |
| ADS-04 | 每天 08:00 至 22:00，暂按每小时整点 | 根据活动编号核对名称。SP 名称要包含对应 SKU。SEM 按 SKU 或 MSKU、商品 ID、三或四位月日用短横线连接，例如 `YC001-123-1228`。改名后等待同步和下次扫描。 |
| SALE-11 | 每天 09:30 | 核对 D 级且 WFS 可售大于零的商品，在运营日志填写实际操作。最近 5 个有记录的日期正文都为空才提醒。同日只算一次，缺行日期跳过，系统事件不算人工填写。排除测品、归档、清货和断货。 |
| SALE-04 | 周一、周四 09:45 | 核对截至前天的近 7 天加权毛利率是否低于 8%。已通过清货审批的商品即使计划到期也排除。 |

## 数据来源与排查

- ADS-04 取 `ods_walmart_sem_performance_daily` 最新有效日报及 `biz_ads_campaign_config` 的 SP 商品链接，关联 `mart_listing_management_current`。SEM 兼容同基础码的历史变体。SP 商品链接缺失或 SKU 不唯一时查看 `unresolved` 计数，先核实同步与归属。无法确认已修正时保留原标记。
- SALE-11 取 Listing 的 `product_grade`、可售量及生命周期，结合 `listing_archive_states`。按账号、店铺、商品合并 `ops_manual_operation_logs` 和 `ops_system_operation_events`，按洛杉矶业务日判断人工正文。
- SALE-04 读取 `mart_daily_sales_item_day`，按同账号的 `biz_clearance_applications.approval_id` 关联 `app_approval_requests`，只排除审批类型为 `clearance_request` 且状态为 `approved` 的对应商品。
- 查看 `ops_alert_script_runs` 中的执行摘要及 `ops_alert_script_marks` 的对象标记。ADS-04 和 SALE-11 在投递确认后记录首报，持续异常不重复提醒，确认恢复后可再次触发。ADS-04 每次发送前复核窗口，超过 22:00 这一分钟后停止，未送达项留待下次扫描重新判断。

## 验收和回退

在 backend 目录用 `RUN_LOCAL_APPROVAL_PG=1 python -X utf8 -m pytest tests/modules/alert_scripts -q --tb=short -rs` 回归，229 项通过。使用临时 PostgreSQL 和模拟发送，验证关闭外发、去重、消警、重试、跨窗口和审批状态。未做真实飞书或常驻调度验收。

测试发布前需单独确认迁移路径和授权。先核对两张状态表及业务来源表，避免直接升级全部迁移。上次检查测试环境没有 Worker、Beat 和飞书应用凭据，外发开关已开启。先隔离外发并核实测试群重定向，再按获批范围验证调度和收件。运营角色工作台入口另行授权。

如需回退，停止本次新增调度并核对队列中的待发任务，恢复上一版告警代码和调度配置，保留执行记录和发送标记，避免重发。无需回退数据库结构。
