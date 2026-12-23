# 可预警指标注册表与配置交互设计（草案 v3，按 t3/t6 复核修订）

- 日期：2026-12-17（v1）/ 2026-12-17（v2 修订）/ 2026-12-18（v3 修订）
- 角色：架构师（designer），任务 t2 初稿、t5 按 t3 复核意见修订、t7 按 t6 复核意见修订
- 性质：只读设计文档，不改业务代码、不改 `.env`、不提交、不连接数据库/外部 API
- 审核对象：项目负责人 / Codex
- 关联证据：t1 调研结论、t3 复核（needs_revision，F-01 ~ F-13）、t6 复核（needs_revision，F-14 ~ F-21）、`docs/data-sources/decisions/notification-purchase-plan-failure.md`、`docs/delivery/backend-data-source-decision-gate.md`、`PRPs/notification-purchase-plan-v2.md`

## 修订记录（v2，对应 t3 复核）

| 发现 | 级别 | 修订处置 |
|---|---|---|
| F-01 | blocker | P1 候选指标 `pmc_purchase_board.overdue_purchase_order` 状态改为 `NEED_OWNER_DECISION`；明确采购看板决策明确排除“通知推送”，不得复用其 `READY_FOR_PRP` 结论；必须新建 `notification-metrics-catalog-decision.md` 对“通知用途”单独分类并获负责人批准后才可进入 PRP/实现；§0/§1/§4.2/§6/§7 同步修正，当前无任何 `READY_FOR_PRP` 指标（§1.4） |
| F-02 | high | 权限键全部改用 canonical 页面/请求策略键；删除 `pmc:purchase:read`/`products:read`/`sales:daily-sales:read`/`business-rules:read` 等 legacy 用法；说明 `/api/business-rules/` 被 request policy 重写为 `page:settings:fee-rules:view` 以及新接口实际生效权限与可选显式 `RequestPermissionRule`（§2.1/§2.4/§1.2） |
| F-03 | high | 个人收件人改为新增独立收件人目录接口，只返回加密映射（`nc2_`）人员名称与内部 ID，不返回/不落库明文 `open_id`，明确排除 live 目录人员；新增群白名单（获批群）机制设计；§4.1/§2.3/§6 验收更新 |
| F-04 | high | 删除无证据的 `Asia/Shanghai` 业务日与 `{business_date}` 去重键；记录 `overdue_days` 为 DWS 刷新时快照（写入方 `refresh.py`/`auto_refresh.py`/`overrides.py`/`scripts/refresh_pmc_purchase_dws.py`，默认 UTC 日期；读取服务另用 `date.today()`），`dws_purchase_board` 无 business_date 列；时区/业务日/新鲜度阈值标 `NEED_OWNER_DECISION`；去重改为“状态指纹变化”模型（§1.4/§2.3） |
| F-05 | high | P1 指标改名为“采购看板行逾期天数（含待审批/待采购计划与待到货采购单）”；列明 `stage_code` 各阶段来源（S1 待审批、S2 待采购/采购单待下单、S3/S4 待到货、S9/S0），默认条件建议以 `stage_code` 限定范围（§1.4）。**阶段口径在 v3 F-14 更正：仅采购单阶段 S2 待下单/S3/S4（S0/S9/UNKNOWN 说明），不含 S1 与计划级 S2** |
| F-06 | high | 产品指标条件改为 `calculation_status != 'ok'`（取值 `ok/pricing_unavailable/storage_unavailable/invalid_denominator`）；说明 `root_missing_codes` 为 API 计算字段非存储列，`dws_sku_base_profile_current` 无 `calculation_status` 仅 `missing_fields_json`；新鲜度字段改为表列 `calculated_at/updated_at`，`list_freshness_at/latest_observed_at` 仅为响应 meta；保持 `NEED_OWNER_DECISION`（§1.4/§8） |
| F-07 | medium | Listing 指标补 `mart_walmart_monitor_listing_current` 为权威表，说明 effective 值 `coalesce(monitor.*, mart_listing_management_current.*)` 优先级、`buybox_status`/`is_hijacked` 为业务维护列、`wfs_available_quantity`/`average_rating` 由 `dim_walmart_listings` 刷新；不得以未确认 current 值替代日快照；保持 `NEED_OWNER_DECISION`（§1.4/§8）。**v3 F-15/F-16 更正：monitor 表无 `wfs_available_quantity` 列；`buybox_status`/`is_hijacked` 业务维护列仅指 `mart_listing_management_current`，monitor 同名字段由监控投影写入** |
| F-08 | medium | 补充 legacy 管道：`POST /api/business-rules/connectors/notifications/queue` 手工 HTTP 入队（6 个 EVENT_KEYS，含 `inventory_alert`）+ `dispatch_pending`（`BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED` 默认关闭）；区分“自动生产者”与“手工入队”；新增互斥/退役策略与负责人问题（§0/§2.3/§3.2/§7） |
| F-09 | medium | 列出 engine 对全局 `FIELDS` 的全部依赖点（`validate_fields`/`_one`/`render_template`/`simulate`/`FIELDS`）及动态字段解析改造；`decode_rule` 回滚兼容方案：回滚前暂停新规则、导出并隔离 `metric_alert` 规则到 `nm2_` 命名空间，旧版本不读新规则；补保存/模拟/渲染/回滚测试（§2.2）。**v3 F-21 更正：改用隔离表 `ops_notification_rule_quarantine` 并从模板表移除，避免 legacy `/templates` 列出** |
| F-10 | medium | 不再声称 `biz_config_audit` 或规则 `history` 满足审计；新增追加式审计表 `ops_notification_rule_audit`（含 rule_version/activation_id/reason 等），`history` 仅保留为草稿版本记录（可变、上限 25）；环境变量开关无法由应用层审计，改为“开关观测记录 + 部署变更单”并列为负责人决策项（§3.1） |
| F-11 | medium | 投递唯一键纳入 `activation_id`；当前态 DWS 事件改为“首次观察 + 状态指纹变化”才产生事件，重复提醒由 tick 按规则冷却/日上限评估（P3）；生产者枚举全部 DWS 写入方（`auto_refresh.py:26`、`overrides.py:141`、`backend/scripts/refresh_pmc_purchase_dws.py:60`）；强制事务性 outbox + 强制水位补扫（§2.3） |
| F-12 | medium | 补 `NOTIFICATION_RULE_PAUSE_FIRST`、`NOTIFICATION_RECIPIENT_UNSUPPORTED`、`NOTIFICATION_GROUP_NOT_APPROVED` 等错误码；修正 P1 验收措辞（测试用隔离测试库，不连生产库/不调外部 API/不改 old-system；区分本调研未提交与实现交付）；`freshness_max_minutes` 未确认前不写固定示例值（§2.5/§6） |
| F-13 | low | §8 证据索引补齐各指标写入方行号（`refresh.py`/`auto_refresh.py`/`overrides.py`/`scripts/refresh_pmc_purchase_dws.py`、`data_pages_real_sync.py`、`data_pages_business_rules_v2.py`、`anomaly_detection.py`、`auto_case_writer.py`、`product_management/service.py` 等），并单列“未核实项 / NEED_OWNER_DECISION”清单 |

> 约束：本文件位于 `docs/` 下，不出现项目前缀字样（环境变量全名只在实现 PRP 中记录，本文只写去掉前缀后的变量名）。

## 修订记录（v3，对应 t6 复核）

| 发现 | 级别 | 修订处置 |
|---|---|---|
| F-14 | high | 更正采购看板阶段口径：`dws_purchase_board` 行只来自采购单明细，只经 `classify_order_stage` 得到采购单阶段 S2 待下单 / S3 / S4（及 S0 作废、S9 已完成、UNKNOWN 说明）；删除“S1 待审批、S2 计划待采购”的纳入表述。`classify_plan_stage`（S1/计划级 S2）无应用调用；待采购计划由 `dwd_purchase_plan` 经 `/plans/pending` 提供，不在 `dws_purchase_board`。`pending_purchase_stage` 重定义为基于 `dwd_purchase_plan` 的候选并保持 `NEED_OWNER_DECISION`；同步修正 §0/§1.4/响应示例/§7/§8/未核实项 |
| F-15 | high | 删除 `wfs_available_quantity` 的 `coalesce(monitor.*, listing_mart.*)` 错误：monitor 表无该列、effective 合并不含该字段；页面始终取 `mart_listing_management_current.wfs_available_quantity`（`repository.py:1142,1155,1752`、`service.py:1349`）；日快照来自 `fact_walmart_listing_inventory_daily`（`models.py:206-216`）。同步修正 §1.4/§8/未核实项 |
| F-16 | medium | 更正 `buybox_status`/`is_hijacked` 归属：`LISTING_MART_BUSINESS_OWNED_COLUMNS`（`data_pages_real_sync.py:102-128`）只作用于 `mart_listing_management_current` 刷新，该表同名字段为业务维护列；`mart_walmart_monitor_listing_current` 的 `buybox_status`/`is_hijacked` 由 `walmart_monitor/projection.py:78-80` 从监控事件写入，非业务维护列。§1.4/未核实项同步 |
| F-17 | medium | 更正 legacy 键覆盖表述：legacy 6 键（`business_connectors/router.py:35-44`）中除 `sync_failed` 外的 5 类（`inventory_alert`、`ads_alert`、`approval_pending`、`ai_completed`、`finance_completed`）属于“其余 9 类引擎事件”且可手工入队；只有 `purchase_alert`/`shipping_alert`/`listing_alert`/`sales_alert` 4 类不被 legacy 接受。§0 与 §2.3 保持一致 |
| F-18 | medium | 状态指纹去重加入单调版本 `state_seq`：`ops_notification_metric_states.state_seq` 每次指纹变化自增；事件 `dedup_key = {metric_key}:{object_key}:{state_seq}:{state_fingerprint}`，A→B→A 时 A 获得新 seq 从而产生新事件；定义冲突时不更新状态表的规则；补 A→B→A 测试（§1.2/§1.3/§2.3/§6） |
| F-19 | medium | 明确事件与激活边界：tick 只对当前 active 激活处理 `event.observed_at >= activation.activated_at` 的 pending 事件；更早的旧激活遗留事件不会被新激活评估/投递（新激活视为重新开始）；补“暂停-重激活-旧事件”测试（§2.3/§3.1/§6） |
| F-20 | low | 更正 pricing current 写入方：真实写入在 `product_management/service.py:879` 的 `_recalculate_one`（`calculated_at` 995、插入 1000、更新 1005）；`recalculate`（660）与 run 创建（688）只是调度入口/运行记录。§1.4/§8 同步 |
| F-21 | low | 回滚隔离改用新表 `ops_notification_rule_quarantine` 并从 `biz_notification_templates` 删除被隔离行（不依赖 `nm2_` 前缀），避免旧 legacy `/templates` 用 `left(event_key,4) NOT IN ('nr2_','nc2_')` 列出；回滚验收覆盖 legacy `/templates` 列表与旧版 `/rules`、`/fields`、`/targets` 读取入口（§2.2/§6） |

## 0. 结论摘要

1. 4 个库存页（`dashboard_inventory_alert`、`warehouse_inventory_detail`、`warehouse_inventory_alert`、`statistics_inventory_analysis`）当前都是 `ComingSoonPage` 占位，且仓库中没有 `/api/warehouse/inventory*` 业务路由（`frontend/src/router/routes.tsx:183-257`、`frontend/src/pages/ComingSoonPage.tsx:1-25`、`frontend/src/config/navigation.ts:147,236,237,434`）。因此**不能**在规则编辑器里把库存页作为“已实现且有权威源”的页面展示，也不得声称现有页面已有库存预警。
2. 事件生产者现状需分三类说明：
   - **V2 试点**：唯一有自动运行期生产者的是 `sync_failed`（采购计划同步失败），读取 `gov_integration_sync_runs` 已提交失败终态，经 `ops_notification_pilot`/`ops_notification_deliveries`（0123）发送（`backend/app/modules/notification_rules/runtime_repository.py:86-103`、`runtime_service.py:83-106`）。
   - **legacy 连接器管道**：`POST /api/business-rules/connectors/notifications/queue` 由超管**手工 HTTP 入队** 6 个旧事件键（`inventory_alert`、`sync_failed`、`ads_alert`、`approval_pending`、`ai_completed`、`finance_completed`），写入 `biz_notification_deliveries`；`dispatch_pending` 仅在部署开关 `BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED=true` 时发送，默认关闭（`backend/app/modules/business_connectors/router.py:35-44,640-732,735-793`）。它不是自动业务生产者，但属于现有可配置外发路径。
   - **其余 9 类引擎事件**（`engine.py:13-106` 声明）没有自动生产者。其中 5 类（`inventory_alert`、`ads_alert`、`approval_pending`、`ai_completed`、`finance_completed`）属于 legacy 的 6 个 `EVENT_KEYS` 之内，可由超管通过 legacy `POST /notifications/queue` 手工入队（仍需 `dispatch_pending` 开关）；只有 `purchase_alert`、`shipping_alert`、`listing_alert`、`sales_alert` 4 类不被 legacy 接受（`router.py:35-44,644-645`）。
3. 当前**没有任何指标满足 `READY_FOR_PRP`**：现有各页数据源决策要么明确排除“通知推送”（采购看板 `docs/data-sources/decisions/pmc-purchase-board-decision.md:12,24`），要么只覆盖页面读取/计算而未覆盖“通知用途、阈值、事件生产者”。按 `docs/delivery/backend-data-source-decision-gate.md` 与 AGENTS.md §11/§11.1，必须先新建通知用途的数据源决策（catalog + runtime）并获负责人批准，指标才能改为 `READY_FOR_PRP` 并进入 PRP/实现。
4. 设计建议：注册表为**代码内静态只读常量**，新增 `GET /pages`、`GET /metrics?page_key=...` 两个只读目录接口（权限沿用 request policy，见 §2.1）；规则编辑器从“业务页面 → 预警指标 → 自动带出条件字段”配置；`NEED_OWNER_DECISION` 指标不进入接口、不进入 UI。
5. 分阶段：P1 = 通知用途 catalog 数据源决策 + 注册表 + 引擎字段解析扩展 + 编辑器（可配置页面/指标，但当前无 `READY_FOR_PRP` 指标时页面为空态）；P2 = 规则级激活、个人 open_id 发送、事件 outbox、审计与开关观测；P3 = 按负责人逐项批准扩页面/指标、重复提醒/升级、试点迁移。既有 V2 试点（0123）保持不变，新链路使用独立表与新开关、默认关闭、超管操作。

## 1. 可预警指标注册表模型

### 1.1 存储形态

建议注册表为后端代码内只读常量（例如拟新增 `backend/app/modules/notification_rules/metric_registry.py`，本任务不创建），用不可变数据结构（`frozen dataclass` / `TypedDict`）声明；不新增数据库表、不写迁移。理由：

- 注册表是“哪些指标已获准配置”的治理清单，随代码评审、PRP、数据源决策一起版本化，避免运行时被写库篡改；
- 避免在数据源决策与 PRP 完成前引入新表；
- 通过只读接口暴露，前端与规则校验共用同一份定义。

### 1.2 注册表条目字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `page_key` | string | 是 | 与 `navigation.ts` / `routes.tsx` 的 `page.key` 对齐（如 `pmc_purchase_board`），不新造页面标识 |
| `page_label` | string | 是 | 页面中文名，用于“业务页面”下拉 |
| `metric_key` | string | 是 | 全局唯一，建议 `{page_key}.{snake_case}` |
| `label` | string | 是 | 指标中文名，用于“预警指标”下拉与规则摘要 |
| `description` | string | 是 | 口径一句话说明，含纳入范围与已知快照语义 |
| `authority_table` | string | 是 | 权威表名，只允许已登记的数据层表（`dws_*`/`mart_*`/`fact_*`/`ops_*`）；多表时用 `authority_tables` 列表并声明优先级 |
| `authority_fields` | string[] | 是 | 参与条件/展示的权威字段清单（必须是存储列；API 计算字段需单独标 `derived_fields`） |
| `aggregation` | enum | 是 | `row`（逐行）/`sum`/`max`/`min`/`avg`/`count`/`latest_snapshot`；必须与权威表粒度一致 |
| `unit` | enum | 是 | `count`/`day`/`percent`/`usd`/`cny`/`bool`/`enum` |
| `business_timezone` | enum 或 `NEED_OWNER_DECISION` | 是 | `America/Los_Angeles`（Walmart 业务日）或 `UTC` 或 `Asia/Shanghai`；无代码证据时必须显式标 `NEED_OWNER_DECISION`，不得臆测 |
| `business_date_field` | string 或 `NEED_OWNER_DECISION` | 是 | 业务日字段；无该列时显式标 `NEED_OWNER_DECISION`（如采购看板无 `business_date` 列） |
| `freshness_field` | string 或 `NEED_OWNER_DECISION` | 是 | 新鲜度字段（表列，如 `calculated_at`、`updated_at`、`detected_at`、`observed_at`）；响应 meta 字段不能直接当表列 |
| `freshness_max_minutes` | int 或 `NEED_OWNER_DECISION` | 是 | 超过该时长视为数据陈旧，评估返回 `unknown` 并记录 `STALE_SOURCE`，不当作 0；未获负责人确认前不得在注册表或接口中写死固定值 |
| `scope_fields` | object | 是 | 可限定范围字段，如 `{"store": "store_id", "sku": "sku", "owner": "owner_uid", "item_id": "item_id"}`；没有的维度不声明 |
| `permission_key` | string | 是 | 读取该指标源数据的 **canonical 页面/请求策略键**（如 `page:pmc:purchase-board:view`、`page:products:listing-management:view`、`page:sales:daily-sales:view`、`page:sales:order-profit:view`、`page:warehouse:wfs-fee-alert:view`、`page:products:product-management:view`）；不得使用已退役 legacy key（`permission_catalog_v2.py:470-488`） |
| `page_permission_key` | string | 是 | 页面查看权限键，与 `permission_key` 在本期候选中相同；保留字段用于区分“页面可见”与“数据读取”权限（若未来需要独立动作键） |
| `trigger_cadence` | enum + 参数 | 是 | `after_refresh`（源表刷新事务内触发，建议主方式）/`tick_minutes`（兜底轮询，数值为提案，需负责人确认）/`daily`（按业务日）；同时声明最小间隔 |
| `state_key_fields` | string[] | 是 | 用于状态指纹的 facts 字段（见 §2.3）；不得使用不存在的业务日列 |
| `dedup_key` | string 模板 | 是 | 事件级幂等键模板：`{metric_key}:{object_key}:{state_seq}:{state_fingerprint}`；`state_fingerprint` 由 `state_key_fields` 的 facts 稳定哈希得到，`state_seq` 为该对象状态表的单调递增版本（§2.3） |
| `object_key_fields` | string[] | 是 | 事件对象标识字段（如采购看板行 `source_account_ref,order_sn,order_item_id,plan_key`） |
| `condition_fields` | object[] | 是 | 由权威字段派生给规则编辑器的条件字段：`{key,label,kind(number|text|enum|bool),operators,unit,enum_values?,default_op?,default_value?}`；`key` 必须存在于 `authority_fields` 或 `derived_fields` |
| `event_key` | string | 是 | 规则在 `biz_notification_templates` 中绑定的事件键；新指标建议统一 `metric_alert`，具体指标由 `metric_key` 区分（待 PRP/负责人确认，见 §7） |
| `status` | enum | 是 | `READY_FOR_PRP` 或 `NEED_OWNER_DECISION`；只有前者可被接口返回、被规则引用 |
| `decision_ref` | string 或 `NEED_OWNER_DECISION` | 是 | 权威数据源决策文件与结论；**必须是覆盖“通知用途”的有效决策**，不能引用明确排除通知推送的决策 |
| `notes` | string | 否 | 缺口、写入方、已知风险 |

`status` 只表达“该指标的数据源/口径（含通知用途）是否足以进入接口 PRP”，不等于接口已实现或已获生产授权。任一指标为 `NEED_OWNER_DECISION` 时不得被 `GET /metrics` 返回、不得被规则校验接受、不得出现在前端。

### 1.3 注册表自身校验（启动/测试期）

- `metric_key` 全局唯一；`page_key` 必须存在于页面清单（仅允许有真实前端组件与权威源的页面）。
- `authority_table` 必须在已登记的数据层表清单内（参考 `docs/data-registry/DATA_INTERFACE_REGISTRY.md` 与 `docs/data-sources/database-layering-standard.md`），禁止 `raw_*`/`ods_*`/临时表直接作为预警源。
- `status=READY_FOR_PRP` 必须带有效 `decision_ref`，且该决策明确覆盖“通知用途”并总体状态为 `READY_FOR_PRP`；否则必须标 `NEED_OWNER_DECISION`。
- 每个指标至少 1 个 `condition_fields`，且每个字段都能映射到 `authority_fields` 或 `derived_fields`；条件字段的 `kind` 与 `unit` 一致。
- `dedup_key` 模板必须包含 `{metric_key}`、`{object_key}`、`{state_seq}`、`{state_fingerprint}`；规则级投递唯一键另由 `{activation_id}`+`{event_id}`+规则+版本+收件人构成（§2.3）。
- `permission_key` 必须属于 canonical 页面/动作/字段键，不得属于 legacy 映射键。

### 1.4 候选指标登记（首批与后续）

> 下表中所有条目当前均为 `NEED_OWNER_DECISION`。`READY_FOR_PRP` 只能在新建的通知用途数据源决策（§4.2）完成、且负责人批准后由负责人/PRP 更新；本表仅给出候选与已核实的字段/写入方/口径。证据行号见 §8。

| page_key | metric_key | 指标/口径 | 权威表.字段 | 聚合/单位/时间语义 | 新鲜度 | canonical 权限键 | 触发（提案） | status |
|---|---|---|---|---|---|---|---|---|
| `pmc_purchase_board` | `pmc_purchase_board.overdue_purchase_order`（P1 候选；名称“采购看板采购单行逾期天数（待下单/待到货）”） | 存储列 `overdue_days`，由 DWS 刷新时以“当天”减阶段起始日/阈值得到；`dws_purchase_board` 行只来自采购单明细（`refresh.py:361-371,411-435,714-723`），只经 `classify_order_stage`（`calculations.py:474-519`）：**S2 = 采购单待下单**（status 1，阈值 `s2_pending_days` 默认 7）、**S3 = 已下单未到货**、**S4 = 部分到货未达 50%**（阈值取 SKU 实际交期，默认 7 天）、**S0 = 作废、S9 = 已完成/已到货、UNKNOWN = 其他**（这些阶段 `overdue_days=0`，不参与预警）。**不含 S1 待审批与计划级 S2 待采购**：`classify_plan_stage`（`calculations.py:423-470`）在全仓库无应用调用；待采购计划由 `dwd_purchase_plan` 经 `/plans/pending` 提供（`repository.py:274-286`、`service.py:236-249,361-387`），不在 `dws_purchase_board`。建议默认条件 `stage_code in [S2,S3,S4]` 且 `overdue_days > 0`（由负责人确认是否再细分）。**时间语义无代码证据**：刷新默认 `today or self.now.date()`，`self.now=datetime.now(UTC)`（`refresh.py:308,326`）；`auto_refresh.py:35` 未传 today；`overrides.py:141` 传 `self.now`；读取服务另用 `date.today()`（`service.py:78-80`）；`dws_purchase_board` 无 `business_date` 列（`gate3_models.py:223-299`），读取 API 不按当日重算。时区/业务日/是否重算标 `NEED_OWNER_DECISION` | `dws_purchase_board.overdue_days`（+`stage_code,threshold_days,due_date,remaining_quantity,wfs_not_ready,owner_uid,store_id,sku,item_id,order_sn,order_item_id,plan_key`） | `row` / `day` / 时间语义 `NEED_OWNER_DECISION`（刷新快照） | `calculated_at`（DWS 刷新写入，`refresh.py:860,926`；`meta.freshness_at=max(calculated_at)`，`service.py:255-256`）；阈值 `NEED_OWNER_DECISION` | `page:pmc:purchase-board:view` | `after_refresh`（DWS 刷新事务内 emit；兜底 tick 为提案） | **NEED_OWNER_DECISION**（采购看板决策 `pmc-purchase-board-decision.md:12,24` 明确“本期只做状态，不推送/不含通知推送”；缺通知用途数据源决策；时区/阈值/阶段范围待确认） |
| `pmc_purchase_board` | `pmc_purchase_board.pending_purchase_plan`（重定义；原 `pending_purchase_stage` 删除） | 待采购计划（**非采购单、非看板行**）：`dwd_purchase_plan` 中 `status=2` 且未转单，按 `first_seen_pending_date`/`create_date` 与 `s2_pending_days`（默认 7，`service.py:55,240`）计算逾期；由 `/plans/pending` 提供（`repository.py:274-286`、`service.py:236-249,361-387`）。是否纳入预警、阈值与事件对象标识（plan_sn）待负责人确认 | `dwd_purchase_plan.plan_sn/status/create_date/first_seen_pending_date/store_id/sku/...`（字段以 `/plans/pending` 返回为准；未列入 `dws_purchase_board`） | `row` / `count`/`day` / 时间语义 `NEED_OWNER_DECISION` | `calculated_at` 不适用（DWD 表，无 DWS 计算列）；新鲜度字段待确认 | 同上 | `after_refresh`（提案；需新增生产者） | **NEED_OWNER_DECISION**（来源不在 `dws_purchase_board`；是否设指标、阈值口径与通知用途均待负责人确认） |
| `pmc_purchase_board` | `pmc_purchase_board.cycle_unstable` | 采购交期不稳定 `unstable=true` | `dws_purchase_sku_cycle.unstable/value_days/sample_count`（SKU 粒度，唯一键 `(source_account_ref,sku)`，`gate3_models.py:305-323`） | `row` / `bool` / 时间语义 `NEED_OWNER_DECISION` | `calculated_at` | 同上 | `after_refresh` | `NEED_OWNER_DECISION`（是否作预警、按 SKU 还是订单行） |
| `products_listing_management` | `products_listing_management.wfs_available_quantity` | WFS 可售库存低于阈值；库存可用量/在途/安全库存口径必须负责人确认 | **当前态**：`mart_listing_management_current.wfs_available_quantity`（页面始终取该表，`repository.py:1142,1155,1752`、`service.py:1349`；`mart_walmart_monitor_listing_current` **无** `wfs_available_quantity` 列，effective 合并不含该字段；`wfs_available_quantity` 由 `dim_walmart_listings` 刷新，`data_pages_real_sync.py:81-92,978-980`）。**日快照**：`fact_walmart_listing_inventory_daily.wfs_available_quantity`（`models.py:206-216`；唯一键 `(snapshot_date_la,source_account_ref,store_id,item_id)`，`models.py:151-181`） | `latest_snapshot` / `count` / `NEED_OWNER_DECISION`（快照 `snapshot_date_la` 为 Walmart 业务日；current 表无业务日） | current 表 `calculated_at`；日快照 `captured_at`（`models.py:213-216`） | `page:products:listing-management:view` | `after_refresh` 或 `tick_minutes`（均提案） | `NEED_OWNER_DECISION`（库存口径、快照 vs 当前态、覆盖度、断货线未定；不得用未确认的 current 值替代日快照） |
| `products_listing_management` | `products_listing_management.low_rating` | 评分偏低；页面现有口径 `0<average_rating<4`（`repository.py:192-194` 附近） | effective 值 `coalesce(mart_walmart_monitor_listing_current.average_rating, mart_listing_management_current.average_rating)`（`repository.py:1461-1468`）；两张 MART 字段均在各自模型中（`data_pages/models.py:901`、`walmart_monitor/models.py` 同名列）；`average_rating` 由 `dim_walmart_listings` 刷新（`data_pages_real_sync.py:92,980`） | `latest_snapshot` / `number` / `NEED_OWNER_DECISION`（评分非业务日） | `mart_listing_management_current.calculated_at`；monitor 表 `observed_at`（`walmart_monitor/models.py:172`） | 同上 | `after_refresh`（提案） | `NEED_OWNER_DECISION`（Listing 异常目前仅页面筛选，无通知生产者；阈值与事件键待定） |
| `products_listing_management` | `products_listing_management.buybox_or_hijack` | 购物车异常或被跟卖 `buybox_status`/`is_hijacked` | effective 值 `coalesce(mart_walmart_monitor_listing_current.buybox_status, mart_listing_management_current.buybox_status)`、`is_hijacked` 特殊 case 见 `repository.py:1445-1460`。**写入方不同**：`mart_listing_management_current` 的 `buybox_status`/`is_hijacked` 属业务维护列（`data_pages_real_sync.py:102-128` 的 `LISTING_MART_BUSINESS_OWNED_COLUMNS`，同步刷新不覆盖；仓库未见自动写入路径）；`mart_walmart_monitor_listing_current` 的 `buybox_status`/`is_hijacked` 由 `walmart_monitor/projection.py:78-80` 从监控事件写入，**非**业务维护列 | `latest_snapshot` / `enum`/`bool` / `NEED_OWNER_DECISION` | `calculated_at` / `observed_at` | 同上 | `after_refresh`（提案） | `NEED_OWNER_DECISION`（通知用途未批准；`mart_listing_management_current` 业务维护列写入方需负责人确认） |
| `sales_daily_sales` | `sales_daily_sales.return_rate_30d` | 30 天滚动退货率；`return_rate_30d = rolling_30d_refund_qty / rolling_30d_actual_sales_qty`，分母 0 为 NULL（data-pages 决策 `:110`） | `mart_daily_sales_item_day.return_rate_30d`（+`ad_spend_amount,ad_ratio,gross_margin,wfs_fee_variance_amount` 等，`models.py:629-747`） | `row` / `percent` / `America/Los_Angeles`（`business_date_la`，registry.py:49） | `calculated_at`；写入方 `data_pages_business_rules_v2.py:573,689,1227`（`_refresh_daily_sales_mart`，含 `return_rate_30d` 更新） | `page:sales:daily-sales:view` | `after_refresh`（按业务日） | `NEED_OWNER_DECISION`（退货率阈值需负责人确认；通知用途未覆盖） |
| `sales_daily_sales` | `sales_daily_sales.ad_ratio` | 广告占比 `ad_spend/net_sales`（data-pages 决策 `:102`） | `mart_daily_sales_item_day.ad_ratio/ad_spend_amount` | `row` / `percent` / `America/Los_Angeles` | `calculated_at` | 同上 | `after_refresh` | `NEED_OWNER_DECISION`（广告花费/归因口径必须负责人确认） |
| `sales_order_profit` | `sales_order_profit.gross_margin` | 订单毛利率低于阈值 | `mart_order_profit_sku_day.gross_margin/gross_profit_amount`（`models.py:750-816`；唯一键 `(business_date_la,source_account_ref,local_sku)`） | `row` / `percent` / `America/Los_Angeles` | `calculated_at`；写入方 `data_pages_business_rules_v2.py:1383-1426`（`_refresh_order_profit_mart`） | `page:sales:order-profit:view`（字段权限另有 `field:sales:order-profit:gross-profit`/`profit-margin`） | `after_refresh`（按业务日） | `NEED_OWNER_DECISION`（利润/成本口径必须负责人确认；`cost_status` 不完整时不得当 0） |
| `sales_order_profit` | `sales_order_profit.refund_loss` | 退款损失金额偏高 | `mart_order_profit_sku_day.refund_loss_amount` | `row` / `usd` / `America/Los_Angeles` | `calculated_at` | 同上 | `after_refresh` | `NEED_OWNER_DECISION`（退款/费用口径与阈值） |
| `warehouse_wfs_fee_alert` | `warehouse_wfs_fee_alert.unit_fee_diff` | WFS 单件费用差异超阈值；`wfs_variance = actual - expected`（data-pages 决策 `:123` 附近；案件字段 `unit_fee_diff`） | `ops_wfs_fee_anomaly_cases.unit_fee_diff/estimated_recover_amount/status/data_freshness_status`（`warehouse_wfs/models.py:236-288`）；证据 `ops_wfs_fee_detection_evidence.evidence_status/detected_at`（`models.py:334-403`） | `row` / `usd`/`count` / 时间语义 `NEED_OWNER_DECISION`（表无业务日列） | `updated_at`/`first_alert_at`/`detected_at`；`data_freshness_status` 由 `warehouse_wfs/service.py:1153-1158` 依据最新证据计算，非直接存储状态 | `page:warehouse:wfs-fee-alert:view`（动作键 follow/archive-request/archive-review/mark-recovered，`router.py:39-58`） | `after_refresh`（检测/建案后） | `NEED_OWNER_DECISION`（写入方 `warehouse_wfs/anomaly_detection.py:95`、`auto_case_writer.py:30,92,201`、`detection_pipeline.py:55`；无通知生产者；事件键与阈值待定；实际账单数据源/合同未获批前不得伪造） |
| `products_product_management` | `products_product_management.calculation_incomplete` | 定价/成本计算不完整：`calculation_status != 'ok'`（取值 `ok/pricing_unavailable/storage_unavailable/invalid_denominator`，`product_management/calculations.py:73-75,258-273`；repository 现有筛选 `!= 'ok'`，`repository.py:733`） | `dws_product_management_pricing_current.calculation_status/wfs_calc_status/storage_calc_status/first_leg_calc_status/calculated_at`（`product_management/models.py:256-338`；表有 `calculated_at:332`、`updated_at:336`）。**`root_missing_codes` 非存储列**：由 `calculations.py:270-273` 计算、API `schemas.py:310` 返回；`dws_sku_base_profile_current` 无 `calculation_status`，只有 `missing_fields_json`（`sku_detail/models.py:277-331`） | `row` / `enum`/`count` / `NEED_OWNER_DECISION` | 表列 `dws_product_management_pricing_current.calculated_at`（真实写入在 `product_management/service.py:879` `_recalculate_one`：`calculated_at` L995、插入 L1000、更新 L1005；`recalculate` L660 与 run 创建 L688 仅调度/运行记录）；响应 `meta.list_freshness_at`/`latest_observed_at` 仅是 API meta（`router.py:71-72,129-130`），不是表列 | `page:products:product-management:view` | `after_refresh`（定价重算后，提案） | `NEED_OWNER_DECISION`（通知用途、缺失成本口径、字段口径未获负责人确认） |
| 库存 4 页 | （不登记） | 占位页，无实现、无 API、无权威读取路径 | — | — | — | — | — | 不进入注册表（页面未实现） |

> 结论：**当前没有 `READY_FOR_PRP` 指标**。P1 候选为 `pmc_purchase_board.overdue_purchase_order`，但采购看板既有决策明确不含通知推送（`pmc-purchase-board-decision.md:12,24`），必须新建通知用途的数据源决策并在其中为每个数据集单独分类；在此之前 `/pages` 返回空列表、`/metrics` 不返回任何指标，编辑器展示空态。其他页面（Listing、每日销售、订单利润、WFS 费用异常、产品管理）同理，须逐项补充“通知用途”的数据集分类、阈值口径、事件生产者与负责人批准后才能改为 `READY_FOR_PRP`。

## 2. 后端契约

### 2.1 新增只读目录接口（建议）

挂在现有前缀 `/api/business-rules/notification-rules` 下，复用统一返回 `{success,data,error,meta,request_id}`。

**实际生效权限（重要）**：`backend/app/core/permission_policy_v2.py:253-258` 对 `/api/business-rules/` 有请求策略重写：`PATCH` → `action:settings:fee-rules:edit`，其他方法（含 GET）→ `page:settings:fee-rules:view`；`permission_for_request` 先于路由声明的权限生效（`permission_policy_v2.py:262-329`，`permissions.py:36-42`）。因此：

- 现有 `notification_rules/router.py:34` 声明的 `business-rules:read` 是 legacy 键（映射到 `page:settings:fee-rules:view`，`permission_catalog_v2.py:486`，已退役/仅作迁移映射），实际请求按策略走 `page:settings:fee-rules:view`。
- 新接口 `/pages`、`/metrics` 若不新增策略规则，实际生效权限为 `page:settings:fee-rules:view`（GET）。目录读取建议**显式声明** canonical 键 `page:settings:fee-rules:view`（与现策略一致，不扩大权限）；若产品希望改为“业务配置”页权限（`page:settings:business-config:view`，见 `permission_catalog_v2.py:251`）或新增动作键（如 `action:settings:notification-rules:view`），必须在 `permission_policy_v2.py` 新增显式 `RequestPermissionRule` 并在 `permission_catalog_v2.py` 登记，属 PRP 范围，列为负责人待确认项（§7）。

| 方法 | 路径 | 实际权限（按现策略） | 说明 |
|---|---|---|---|
| GET | `/api/business-rules/notification-rules/pages` | `page:settings:fee-rules:view`（GET 被策略重写；路由声明同键） | 返回已实现且至少有一个 `READY_FOR_PRP` 指标的页面列表；当前为空数组 |
| GET | `/api/business-rules/notification-rules/metrics?page_key=...` | 同上 | 返回该页面的 `READY_FOR_PRP` 指标及其 `condition_fields`、`scope_fields`、`unit`、`freshness_field`、`trigger_cadence`、`dedup_key`、`event_key`、`permission_key`（canonical 页面键） |

响应示例（`/pages`，决策批准后）：

```json
{
  "success": true,
  "data": [
    {"page_key": "pmc_purchase_board", "label": "采购看板", "permission_key": "page:pmc:purchase-board:view", "metrics_count": 1}
  ],
  "error": null, "meta": null, "request_id": "..."
}
```

响应示例（`/metrics?page_key=pmc_purchase_board`，**决策批准后的示意**；数值字段在批准前保持 `null`，不得写死）：

```json
{
  "success": true,
  "data": [
    {
      "page_key": "pmc_purchase_board",
      "metric_key": "pmc_purchase_board.overdue_purchase_order",
      "label": "采购看板采购单行逾期天数（待下单/待到货）",
      "description": "DWS 刷新时计算的采购单行逾期天数快照；仅采购单阶段 S2 待下单/S3 未到货/S4 部分到货，建议以 stage_code 限定范围",
      "unit": "day",
      "aggregation": "row",
      "business_timezone": null,
      "business_date_field": null,
      "freshness_field": "calculated_at",
      "freshness_max_minutes": null,
      "trigger_cadence": "after_refresh",
      "state_key_fields": ["stage_code", "overdue_days", "wfs_not_ready"],
      "dedup_key": "{metric_key}:{object_key}:{state_seq}:{state_fingerprint}",
      "event_key": "metric_alert",
      "permission_key": "page:pmc:purchase-board:view",
      "page_permission_key": "page:pmc:purchase-board:view",
      "scope_fields": {"store": "store_id", "sku": "sku", "owner": "owner_uid", "item_id": "item_id"},
      "condition_fields": [
        {"key": "overdue_days", "label": "逾期天数", "kind": "number", "operators": ["gt", "gte", "lt", "lte", "eq", "between"], "unit": "day", "default_op": "gt", "default_value": 0},
        {"key": "stage_code", "label": "采购单阶段", "kind": "enum", "operators": ["eq", "in", "not_in"], "enum_values": ["S2", "S3", "S4", "S9", "S0", "UNKNOWN"]},
        {"key": "wfs_not_ready", "label": "WFS 未就绪", "kind": "bool", "operators": ["eq"]}
      ]
    }
  ],
  "error": null, "meta": null, "request_id": "..."
}
```

实现约束：

- `/pages` 只列至少有一个 `READY_FOR_PRP` 指标的页面；`/metrics` 只返回 `READY_FOR_PRP`；`NEED_OWNER_DECISION` 条目不进入响应，不通过 `include_unapproved` 等参数暴露。当前两接口应分别返回 `[]`。
- 响应只含元数据，不含业务数据行、不含真实群 ID / 人员标识 / open_id。
- 按调用者权限过滤：只返回调用者持有 `permission_key`（canonical 页面键）的指标（超管 `*` 通过全部）；后端校验为准，前端隐藏仅体验。注意：`page:settings:fee-rules:view` 决定能否调用目录接口，`permission_key` 决定可见指标范围，二者均需满足。
- 现有 `/fields` 接口保留给旧草稿与 V2 试点兼容；新规则编辑器改用 `/pages` + `/metrics`。

### 2.2 规则条件字段如何由注册表动态生成与引擎扩展

- 注册表是唯一字段白名单：`condition_fields` 的 `key` 直接对应事件 facts 的键，`kind` 决定可选运算符与输入控件（`number`→数值/区间，`enum`→枚举下拉，`bool`→是/否，`text`→文本/标签），`unit` 决定后缀与展示。
- 前端不再维护 `FIELD_LABELS`/`FIELDS` 的硬编码副本作为新规则来源；旧规则仍可用现有 `/fields` 展示（`frontend/src/pages/settings/NotificationRulesPanel.tsx:17-50,172,261-262`）。
- 规则 `RuleSpec` 兼容扩展（在 `backend/app/modules/notification_rules/engine.py:167-225` 增加可选字段）：

```text
RuleSpec:
  ...既有字段...
  page_key: str | None = None
  metric_key: str | None = None
```

**engine 对全局 `FIELDS` 的全部依赖点与改造（F-09）**：

| 依赖点 | 现状 | 改造方式 |
|---|---|---|
| `FIELDS` 全局字典（`engine.py:13-106`） | 10 个旧事件键的字段类型表 | 保留用于旧规则；新增字段解析函数 `resolve_fields(event_key, metric_key) -> dict[str, str]`：`metric_key` 为空→`FIELDS[event_key]`；`event_key == "metric_alert"` 且 `metric_key` 已登记且 `READY_FOR_PRP`→从注册表 `condition_fields` 生成 `{key: kind}`；其余→报错 |
| `RuleSpec.validate_fields`（`engine.py:180-225`） | 用全局 `FIELDS.get(self.event_key)` 校验 `event_key`/字段/运算符/范围 | 增加 `metric_alert` 分支：要求 `page_key`+`metric_key` 均存在，调用 `resolve_fields` 与注册表校验（字段、运算符、`scope_fields`、`event_key` 与指标一致）；旧规则分支保持原逻辑不变 |
| `_one`（`engine.py:228-268`） | `next((types[c.field] for types in FIELDS.values() if c.field in types), None)` 取字段类型，旧实现按字段名跨事件查类型 | 改为接收 `field_types: Mapping[str, str]` 参数（由 `evaluate` 透传），不再全局扫描；保持纯函数、无 SQL/eval/I/O |
| `evaluate`（`engine.py:285-302`） | 调用 `_one` | 增加可选 `field_types` 参数；缺省时按旧逻辑从 `FIELDS[event_key]` 构建，兼容旧调用 |
| `render_template`（`engine.py:349-366`） | 仅替换 `FIELDS.get(event_key, {})` 中声明的字段 | 改为接收 `allowed_fields: set[str]`（由 `resolve_fields` 结果生成）；`event_key`/`message` 仍允许；未登记字段输出“—” |
| `simulate`（`engine.py:305-346`） | 内部 `evaluate` 与 `scope` 依赖全局 `FIELDS` 语义 | 接收 `field_types`，透传给 `evaluate`；`scope` 校验已在 `RuleSpec` 完成 |
| `router.decode_rule` / `public_rule` / `save_rule`（`router.py:54-160`） | `decode_rule` 对任意 `nr2_` 行做 `RuleSpec.model_validate`，失败抛 `RULE_STORAGE_CORRUPT`（500）；`list_rules` 遍历所有 `nr2_` 行 | 新版本 `decode_rule` 支持 `metric_key` 规则；`save_rule` 在写库前调用 `validate_rule_for_registry`（新规则）与 `validate_fields`（旧规则）；`POST /simulate`（`router.py:422-426`）对新规则按注册表校验 |
| 新事件键 | 旧规则用 `event_key` 定位字段 | 新指标统一 `event_key="metric_alert"`，由 `metric_key` 区分；`FIELDS` 不新增 `metric_alert`（避免堆字段），由 `resolve_fields` 动态提供。该命名需在 PRP 中确认 |

**新旧规则共存**：`metric_key` 为空的旧草稿完全走原 `FIELDS` 逻辑；`metric_key` 非空的新规则走注册表逻辑；`/fields` 返回旧 `FIELDS`，`/pages`+`/metrics` 返回新注册表；`RuleSpec` 模型同时接受两类。

**回滚兼容（必须写入 PRP/运行手册）**：旧版本代码的 `decode_rule` 不认识 `metric_alert`，会把含该事件键的 `nr2_` 行判为 `RULE_STORAGE_CORRUPT`，且 `list_rules` 会因单行异常整体 500。另外 `biz_notification_templates` 还被 legacy 连接器模板列表读取（`business_connectors/router.py:486-488` 用 `left(event_key,4) NOT IN ('nr2_','nc2_')`），任何新前缀（如 `nm2_`）都会被旧 `/templates` 列出；legacy 队列（`router.py:652`）也会按 `event_key` 查询模板。因此**不能**用改名保留在模板表内的方式隔离。回滚步骤必须为：

1. 先通过开关关闭新链路并暂停所有新规则激活（保留审计）；
2. 执行受控维护脚本（PRP 内定义，不自动运行）：对 `metric_key` 非空的 `nr2_` 规则，将整行（`event_key,title,body_template,enabled,updated_by,version`）复制到新表 `ops_notification_rule_quarantine`（字段含原 `event_key`、原 `id`、隔离时间、隔离人、原因、原始行 JSON），并在**同一事务**中从 `biz_notification_templates` 删除这些行；原记录同时备份到导出文件/审计表（`ops_notification_rule_audit` 记 `rule_quarantine`）。删除后模板表只剩旧规则与试点/人员映射，旧 `/rules`、`/templates`、`/fields`、`/targets` 均不会读取到 `metric_alert` 行；
3. 回滚应用版本；确认旧版本 `/rules` 列表、legacy `/templates` 列表、`/targets` 正常，试点 0123 不受影响；
4. 重新部署新版本后，用同一脚本反向把 `ops_notification_rule_quarantine` 的行按原 `event_key`/版本号插回 `biz_notification_templates`（冲突时按版本号比较取大并记录差异），复核后标记隔离记录已恢复。

验收须包含：新规则保存/读取/模拟/渲染测试；用“模拟旧版读取器（不含注册表支持）”的测试证明隔离脚本执行后旧版 `/rules` 不报 `RULE_STORAGE_CORRUPT`、legacy `/templates` 与 `/notifications/queue` 不出现 `metric_alert` 行；隔离/恢复脚本幂等与失败回滚（同事务）测试。隔离表本身需在迁移回滚时保留（与审计同策略，有数据时拒绝直接降级）。

### 2.3 事件 outbox 与生产者（P2）

目标：把“源表刷新 → 指标事件 → 规则评估 → 投递”解耦，源表写入方不直接发送飞书，且事件可重放、可去重。

**生产者枚举（F-11）**：以采购看板为例，DWS `dws_purchase_board` 的写入方共有三处，全部必须在同一事务内写 outbox 或进入强制补扫范围：

- `backend/app/modules/pmc_purchase/auto_refresh.py:26` `refresh_purchase_board`（由 `integration_sync/handlers/lingxing_pmc_purchase_sync.py:257` 在采购同步成功后调用）；
- `backend/app/modules/pmc_purchase/overrides.py:141` `PmcPurchaseDwsRefresher(self.session, now=self.now).refresh(...)`（人工覆盖后刷新）；
- `backend/scripts/refresh_pmc_purchase_dws.py:60`（人工/运维脚本刷新，受 `PMC_PURCHASE_DWS_REFRESH_AUTHORIZED` 门禁）。

其他页面（Listing/每日销售/订单利润/WFS/产品管理）同理需逐项枚举写入方（§8 已补行号）；未枚举完全不得接生产者。

**新增表（Alembic 迁移编号由实现 PRP 定，如 0124；不修改 0123）**：

- `ops_notification_events`（事件 outbox）：`id uuid pk`、`event_key`、`metric_key`、`page_key`、`object_type`、`object_key`（由 `object_key_fields` 拼成稳定串）、`state_seq`、`state_fingerprint`、`source_table`、`source_pk`、`source_calculated_at`、`observed_at`、`facts jsonb`、`dedup_key`（唯一索引）、`status`（`pending|evaluated|dispatched|suppressed|cancelled`）、`created_at`。
- `ops_notification_metric_states`（当前态对象状态表）：`metric_key`、`object_key`、`state_seq`（从 0 起单调递增）、`last_state_fingerprint`、`last_event_id`、`last_observed_at`、`last_notified_at`；唯一 `(metric_key, object_key)`。用于“状态变化才触发”与重复提醒判断。
- `ops_notification_rule_activations`（规则级激活）：见 §3。
- `ops_notification_rule_deliveries`（规则级投递）：`id`、`event_id`、`activation_id`、`rule_id`、`rule_version`、`recipient_kind`（`group|person`）、`recipient_ref`（获批群 ID 或人员映射 ID，不存明文 open_id）、`status`（沿用 `queued|retry|sent|failed|unknown|blocked|skipped`）、`attempts`（0..3）、`reason`、`provider_message_id`、`created_at`、`created_by`、`next_attempt_at`、`last_attempt_at`；唯一约束 `(activation_id, event_id, rule_id, rule_version, recipient_kind, recipient_ref)`。含 `activation_id` 后，暂停后以同版本重新激活（新 `activation_id`）不会因旧投递被挡住；同一激活内同一事件同一收件人只投递一次。事件与激活边界见下文（F-19）：新激活只处理 `observed_at >= activated_at` 的事件。
- `ops_notification_rule_audit`（追加式审计，§3.1）。
- `ref_notification_approved_targets`（获批收件人白名单，§4.1）。

**当前态 DWS 的事件语义（F-04/F-11）**：`dws_purchase_board` 是刷新时覆盖的当前态，没有 `business_date` 列。事件规则：

1. 刷新事务内对每个对象计算 `state_fingerprint = hash(metric_key + object_key + 按 state_key_fields 取值的 facts 稳定序列化)`，与 `ops_notification_metric_states.last_state_fingerprint` 比较（对 `(metric_key, object_key)` 行加锁/使用 `INSERT ... ON CONFLICT` 串行化同一对象的并发刷新）：
   - 无记录（首次观察）→ 插入状态行 `state_seq=1`、`last_state_fingerprint=当前`，插入新 `ops_notification_events`（`state_seq=1`，`dedup_key = {metric_key}:{object_key}:1:{state_fingerprint}`）；
   - 指纹不同（状态变化，包括 A→B→A 的回归）→ 将 `state_seq` 自增 1（`state_seq = state_seq + 1`），更新 `last_state_fingerprint`，并以**新的** `state_seq` 插入事件（`dedup_key = {metric_key}:{object_key}:{state_seq}:{state_fingerprint}`）；A→B→A 时第二次 A 的 `state_seq` 已不同于首次 A，因此不会与旧键冲突，B→A 的变化不会被吞；
   - 指纹相同 → 不产生新事件，仅更新 `last_observed_at`，**不改变** `state_seq` 与 `last_state_fingerprint`；
   - **冲突规则**：插入事件若因 `dedup_key` 冲突（`ON CONFLICT DO NOTHING` 未插入）说明该 `(object_key, state_seq, fingerprint)` 已处理（并发或补扫重放），此时**不得**再自增 `state_seq` 或改写 `last_state_fingerprint`，只允许把 `last_event_id` 指向已存在事件并更新 `last_observed_at`；状态表的 `state_seq`/`last_state_fingerprint` 只在“本次比较确认指纹变化且新事件成功插入（或状态行首次建立）”时更新，保证状态表与事件一一对应、不会出现“状态已更新但事件未生成”。
2. 重复提醒（状态未变但规则允许周期性再提醒）在 P3 由 tick 基于 `ops_notification_metric_states` 与当前激活规则按冷却/日上限重新评估，生成“提醒事件”时在 `state_fingerprint` 后加时间桶 `{bucket}`；P2 只做 `on_enter`（首次/状态变化），不做重复提醒。是否支持重复提醒及时间桶粒度列负责人确认。
3. 去重键不依赖不存在的业务日；时区/业务日若负责人确认（如按 UTC 日期分桶），在 P3 通过 `state_key_fields`/模板扩展实现，不改表结构。

**生产者流程（强制事务性 outbox + 强制补扫）**：

1. 源表刷新方在同一数据库事务内完成“写 DWS + 更新状态表 + 写 outbox”，与 DWS 一起提交或一起回滚；**禁止**“提交后再写 outbox”而不留补扫。outbox 只写事件，不调用飞书、不写投递。
2. 评估 tick（扩展现有 `business_connectors.notification_tick` 或独立 tick，沿用 Celery `notifications` 队列与既有 Beat，`backend/app/modules/business_connectors/tasks.py:19-29`、`backend/app/celery_app.py:21,147-148`）：读取 `pending` 事件，按 `metric_key` 取当前 `active` 规则快照，**仅处理 `event.observed_at >= activation.activated_at` 的事件**（F-19：暂停-重激活后，旧激活时期产生、仍为 `pending` 的历史事件不进入新激活的评估；它们保留为 `cancelled`/`suppressed` 并记原因 `BEFORE_ACTIVATION`，避免重激活时补发旧事件）。对范围内事件校验 `status=READY_FOR_PRP`、新鲜度（超过 `freshness_max_minutes` 记 `STALE_SOURCE` 并置 `unknown`）、作用域与条件，计算 `match|no_match|unknown`；命中则检查冷却/日上限，按收件人展开生成 `ops_notification_rule_deliveries`（`queued`），事件置 `dispatched`；未命中置 `evaluated` 并记录 trace/原因。若同一事件存在多个激活（理论上同一 rule 同时仅一个 active；不同规则各自独立评估），每条规则按自己的激活边界判断。
3. **强制水位补扫**：每次 tick 必须按注册表 `freshness_field`（如 `calculated_at`）水位扫描源表，对 `ops_notification_metric_states` 中不存在或指纹不同的对象补写事件（类似试点 `failed_runs` 的 `NOT EXISTS` 去重，`runtime_repository.py:86-103`），不得作为可选步骤；补扫同样使用 `state_fingerprint` 幂等。这样可覆盖“刷新事务成功但 outbox 写入失败/脚本写入未接 emit”的情形。补扫需限批（如每 tick 最多 N 行）并在 PRP 中定上限，不得在 API route 里实时扫描大表。
4. 投递 worker：取 `queued/retry` 且到期的投递，调用群/个人发送（`send_group_text` 已有，`backend/app/modules/iam/feishu_service.py:157-181`；个人发送需新增，见 §4）；只以飞书返回 `message_id` 记为 `sent`；超时/5xx/未知响应进入 `retry` 或 `unknown`，超过窗口置 `unknown` 并人工核对（参考试点 `runtime_service.py:203-285` 的语义）。投递前校验激活仍为 `active`，否则标 `blocked`。

**幂等键汇总**：

- 事件：`dedup_key = {metric_key}:{object_key}:{state_seq}:{state_fingerprint}`（唯一，不依赖规则）；`state_fingerprint` 仅由注册表 `state_key_fields` 的 facts 决定；`state_seq` 由对象状态表单调递增，冲突时不推进状态表（见上）。
- 规则层投递键：`{activation_id}:{event_id}:{rule_id}:{rule_version}:{recipient_kind}:{recipient_ref}`（唯一约束，见上）。
- 投递重试使用同一 `delivery_id` 作为飞书 `uuid`（参考 `send_group_text` 的 `delivery_id`，`feishu_service.py:170`）。
- 冷却与日上限沿用现有语义：按规则/收件人维度在投递表统计，`skipped/blocked` 不计入（参考 `runtime_repository.py:105-115`）。

**与 legacy 连接器管道的关系（F-08）**：legacy 管道（`POST /api/business-rules/connectors/notifications/queue`，`router.py:640-732`）接受 6 个旧 `EVENT_KEYS` 并写 `biz_notification_deliveries`；`dispatch_pending` 默认关闭（`router.py:735-793`），由 `notification_tick` 调用（`business_connectors/tasks.py:20-25`）。新链路不写入 `biz_notification_deliveries`、不使用 legacy `biz_notification_routes`/`biz_connectors`。互斥与退役策略：

- `metric_alert` 不加入 legacy `EVENT_KEYS`；新规则不通过 legacy 路由发送。
- P2 起新规则激活接口检查规则不处于 legacy 路由覆盖（旧事件键规则）；legacy 队列保留给既有手工运维用途，但在新链路 PRP 中须明确其去留（负责人决策项 §7）：方案 A 保持现状仅手工入队（默认关闭不变）；方案 B 在通知规则页隐藏/标注旧入口并纳入退役计划；方案 C 迁移到新链路后移除 `notifications/queue`。任何方案都不得把新指标事件接到 legacy 管道。
- 数据源决策必须覆盖 legacy 管道是否继续作为外发路径（当前只有 `docs/architecture/BUSINESS_CONFIG_V2_FEISHU_AI_DELIVERY.md:22,44,50` 描述，不是数据源决策）。

### 2.4 默认关闭与权限

- 新运行链路独立部署开关（建议变量名 `NOTIFICATION_METRICS_ENABLED`，完整名称只写入实现 PRP/部署说明，`docs/` 不写项目前缀；默认关闭；仅 `dev/test/staging` 接受真实配置，生产需负责人单独批准，参考试点 `runtime_service.py:36-54`）。关闭时：目录接口只读可用；规则可保存草稿；激活接口返回 409 `NOTIFICATION_METRICS_DISABLED`；tick 直接返回，不访问外部服务。
- 权限：目录读取按 §2.1 的实际策略 `page:settings:fee-rules:view`（canonical）；规则新增/修改、激活/暂停、试发、投递查询要求超管（`require_super_admin`，`backend/app/core/permissions.py:67-72`），与现有 `write_perm`（`router.py:35`）和试点一致；不硬编码角色名。若 PRP 决定为通知规则单独授权，必须新增 canonical 动作键与 `RequestPermissionRule`，不得复用 legacy `business-rules:write`。
- 数据范围：事件由注册表声明的可信 `source_account_ref`/源表范围生成，不接受用户输入的表名/账号；规则 `scope` 只能缩小范围；投递内容只含注册表 `condition_fields` 允许的 facts 与固定文本模板，不回显源响应、凭据或未登记字段。
- 开关变更审计：环境变量无法由应用层审计（见 §3.1）；部署变更走运维变更单/发布记录，应用层只记录“观测到的开关状态变化”。

### 2.5 错误码（建议，统一 4xx/409）

| 错误码 | HTTP | 场景 |
|---|---|---|
| `NOTIFICATION_METRIC_NOT_APPROVED` | 422 | 规则引用 `NEED_OWNER_DECISION`/不存在指标 |
| `NOTIFICATION_METRIC_PAGE_MISMATCH` | 422 | `page_key` 与指标不匹配 |
| `NOTIFICATION_METRIC_FIELD_UNREGISTERED` | 422 | 条件/范围字段不在注册表 |
| `NOTIFICATION_METRIC_OPERATOR_UNSUPPORTED` | 422 | 运算符与字段类型不符 |
| `NOTIFICATION_METRIC_EVENT_MISMATCH` | 422 | `event_key` 与指标注册不符 |
| `NOTIFICATION_METRICS_DISABLED` | 409 | 运行开关未开或环境不允许 |
| `NOTIFICATION_METRIC_PRODUCER_UNAVAILABLE` | 409 | 该指标尚无批准的事件生产者（P1/P2 激活时） |
| `NOTIFICATION_RULE_VERSION_CHANGED` | 409 | 激活时 `expected_version` 不匹配（并发/草稿已更新） |
| `NOTIFICATION_RULE_PAUSE_FIRST` | 409 | 规则已有 active 激活，需先暂停再激活其他版本/重新激活（§3.1） |
| `NOTIFICATION_RULE_NOT_FOUND` | 404 | 规则不存在 |
| `NOTIFICATION_RULE_IN_LEGACY_PIPELINE` | 409 | 规则被 legacy 连接器路由/试点占用，不能在新链路激活 |
| `NOTIFICATION_RECIPIENT_UNSUPPORTED` | 422 | 选择了 P2 不支持的收件人类型（如动态业务负责人）或空收件人 |
| `NOTIFICATION_GROUP_NOT_APPROVED` | 422 | 群不在获批白名单（§4.1） |
| `NOTIFICATION_PERSON_NOT_MAPPED` | 422 | 人员不在加密映射目录/未启用 |
| `NOTIFICATION_STORAGE_UNAVAILABLE` | 409 | 新迁移未执行（与试点 `NOTIFICATION_PILOT_STORAGE_UNAVAILABLE` 区分） |

## 3. 规则启用 / 发布模型（替代单槽试点）

### 3.1 规则级激活状态与审计

- 规则草稿仍保存在 `biz_notification_templates` 的 `nr2_` 命名空间，沿用版本号与 `history`（`router.py:104-160`、`router.py:387-419`）；草稿 `enabled` 保持 `false`，实际运行状态由激活表决定。**注意**：`history` 是 `body_template` 内可变 JSON，`MAX_HISTORY=25`（`router.py:40,139-141`），会被后续编辑截断，**不能作为合规审计**，仅作草稿版本回滚用途。
- `ops_notification_rule_activations`：`activation_id uuid pk`、`rule_id`、`rule_version`、`rule_snapshot jsonb`（激活时冻结）、`page_key`、`metric_key`、`status`（`active|paused|superseded|revoked`）、`activated_at/by`、`paused_at/by`、`ended_at`、`end_reason`；部分唯一索引保证同一 `rule_id` 同时最多一个 `active` 激活。
- 建议接口（均在 `/api/business-rules/notification-rules` 下，超管）：
  - `POST /rules/{rule_id}/activate` body `{expected_version}`：校验版本、注册表（`READY_FOR_PRP`）、生产者可用性、开关、与试点/legacy 互斥；若已有 active 激活，返回 409 `NOTIFICATION_RULE_PAUSE_FIRST`（或 P3 增加原子替换）；成功写激活快照并审计。
  - `POST /rules/{rule_id}/pause`：将 active 置 `paused`，记录暂停人/时间；待投递的该激活投递标记 `blocked`（类似试点 `runtime_service.py:211-226`）。
  - `GET /rules/{rule_id}/activations`、`GET /activations/{activation_id}/deliveries`：激活与发送记录。
- 版本锁定：激活后运行只读 `rule_snapshot`，修改草稿生成新版本但**不影响**已激活版本；应用新版本须先暂停再激活新版本，激活前用 `expected_version` 防并发覆盖（参考试点 `pilot_router.py:56-81`）。
- 暂停/回滚：
  - 暂停保留激活与投递审计；恢复 = 以当前规则版本重新激活（新 `activation_id`）；新激活只评估 `event.observed_at >= 新激活.activated_at` 的事件（§2.3），旧激活遗留的 `pending` 事件在新激活处理时置 `cancelled`/`suppressed` 并记 `BEFORE_ACTIVATION`，不补发。
  - 历史版本“恢复”沿用现有语义：生成一个 `enabled=false` 的新草稿版本（`router.py:405-419`），不自动激活；需显式激活。
  - 回滚到旧激活版本：以旧版本快照对应的规则版本重新激活（若规则历史仍在），或恢复为新草稿再激活；不得删除既有投递/审计记录。
  - 应用版本回滚见 §2.2 隔离脚本；迁移回滚见 §3.2。
- **审计（F-10）**：现有 `biz_config_audit` 只有 `id/actor/action/object_id/created_at`（迁移 `20261025_0059_business_connector_control.py:164-177`），不满足需求，不复用其作为规则审计。新增独立追加式表 `ops_notification_rule_audit`：
  - 字段：`id uuid pk`、`occurred_at timestamptz not null default now()`、`actor_ref varchar(128) not null`、`action varchar(48) not null`（`rule_save|rule_restore|rule_activate|rule_pause|rule_reactivate|rule_rollback|target_approve|target_revoke|switch_observed`）、`rule_id uuid`、`rule_version int`、`activation_id uuid`、`page_key`、`metric_key`、`reason varchar(500)`、`detail jsonb not null default '{}'`、`request_id varchar(128)`；索引 `(rule_id, occurred_at)`、`(activation_id, occurred_at)`、`(occurred_at)`。
  - 不可变：仅 `INSERT`；应用角色不授予 `UPDATE/DELETE`（迁移中不建 ORM 更新路径；测试验证无更新/删除语句）；保留期由负责人确认（建议与审计规则一致，至少覆盖规则生命周期）。
  - 覆盖动作：规则保存/恢复、激活、暂停、重新激活、回滚、收件人白名单增删、开关状态观测；不写明文凭据/open_id/完整群 ID（群用内部引用 ID）。
  - 草稿 `history` 保留现状，不作为审计；数据源决策需把审计表列为 `NEW_SYSTEM_OWNED`。
- **开关审计**：运行开关是部署环境变量，应用层无法感知“谁在何时改了开关”。方案：① 每次 tick 启动/变化时写一条 `switch_observed`（记录观测到的有效状态、进程启动标识、时间，旧值→新值）——这是观测记录，不是变更审计；② 权威变更记录由部署变更单/发布记录承担（运维规则已有要求）；③ 是否把开关改为数据库配置表（可页面切换、需超管+审计）列为负责人决策项（§7）。

### 3.2 与既有 V2 试点（0123）及 legacy 管道的兼容 / 迁移

- 0123 的 `ops_notification_pilot` 是单槽（`slot boolean pk` + `ck_notification_pilot_single_slot`，`backend/alembic/versions/20261217_0123_notification_pilot.py:16-30`），仅服务 `sync_failed` 采购计划试点；`pilot_router.py` 与 `runtime_service.py` 的激活/暂停/试发/投递接口**保持不变**，不修改其语义。
- 新链路使用独立表（§2.3）与独立端点，P2 不迁移、不双写试点表；为防止同一规则同时走两条链路，新激活接口检查该 `rule_id` 当前不是试点激活规则（否则 409 `NOTIFICATION_RULE_IN_LEGACY_PIPELINE`），试点 `bind_pilot` 也检查该规则不在新 active 激活中（互相返回 409）。试点开关与新开关相互独立，均默认关闭。
- legacy 连接器管道（`/notifications/queue` + `dispatch_pending`）保持现状、默认关闭；新链路不接入；其去留（保持/隐藏/退役）列入负责人问题（§7）并在运行数据源决策中记录。
- 后续（P3，需单独 PRP）迁移选项：
  - 方案 A（推荐）：试点退役前保持不动；新链路先承接新指标；待负责人批准后暂停试点，将其规则快照转成一条新 `ops_notification_rule_activations`（同规则/版本、同群收件人），旧表保留只读审计；
  - 方案 B：长期保留试点作为 `sync_failed` 专用通道，新链路不接管。
- 回滚：新迁移的 `downgrade` 在存在审计/投递/事件记录时失败关闭（沿用 0123 的做法，`0123_notification_pilot.py:65-73`）；运行开关关闭后 tick 不发送；已入队投递在工作任务选中时标 `blocked`。

## 4. 收件人与数据源决策

### 4.1 收件人（F-03）

**现状问题**：现有 `GET /targets`（`router.py:196-271`）把 `fetch_live_targets()` 返回的飞书目录实时人员并入 `people`，live 人员 `id=user.open_id`、`enabled=true`、`mapped=true`（`live_targets.py:54-82`），live 群全部 `enabled=true`（`live_targets.py:85-118`）。因此新规则**不得**复用 `/targets` 作为收件人目录，否则会允许选择 live 人员并把 `open_id` 作为 `people_ids`/`recipient_ref` 存库，违反“前端仅见名称、不存明文 open_id”的安全边界。

设计：

- **新增独立收件人目录接口**（建议 `GET /api/business-rules/notification-rules/recipient-directory`，超管）：只返回
  - `groups`：来自**获批群白名单** `ref_notification_approved_targets`（`kind='group'`）的 `{id(内部引用), name, enabled}`；不含 live 目录群。
  - `people`：只来自加密映射 `nc2_` 文档（`body_template` 内含 Fernet 加密的 `feishu_open_id`，`router.py:274-353`）的 `{id(映射 UUID), name, employee_key, enabled, mapped}`；**不返回 open_id**，不合并 live 人员。
- **群白名单机制**：`ref_notification_approved_targets` 字段：`id uuid pk`、`kind`（`group|person`）、`target_ref`（群：`chat_id` 的加密存储或哈希+展示名；人员：`nc2_` 映射 ID）、`display_name`、`enabled`、`approved_by`、`approved_at`、`revoked_at/by`、`reason`；仅超管可增删，写 `ops_notification_rule_audit`（`target_approve`/`target_revoke`）。新规则收件人只能从该目录选择；`/targets` 中 live 群不自动获批，`NOTIFICATION_GROUP_NOT_APPROVED` 拒绝未获批群。群 ID 不写入日志、不进入文档/设计文本；发送时服务端解密/读取。
- **个人发送**：新增 `FeishuService` 个人文本发送方法（`receive_id_type=open_id`，带 `uuid=delivery_id`，只接受 `ou_` 格式 open_id），不写日志中的 open_id；发送前从 `nc2_` 映射解密并校验 `ou_` 格式，失败返回 `NOTIFICATION_PERSON_NOT_MAPPED`。现有 `_resolve_receiver_ids`（`feishu_service.py:235-247`）与 `_send_interactive_card` 可作为参考，但文本发送需独立实现，避免复用卡片路径。`recipient_ref` 只存人员映射 UUID，不存 open_id。
- **动态业务负责人**（`sku_owner`/`store_owner` 等）：P2 不实现；`engine.RecipientSet.dynamic_roles` 保持声明但新规则校验拒绝（`NOTIFICATION_RECIPIENT_UNSUPPORTED`），避免“选了却不发”。归属解析口径与数据范围待负责人决定（P3）。
- 旧草稿与 V2 试点继续使用现有 `/targets` 与试点单一群配置，行为不变。
- 个人发送与新目录接口涉及员工个人标识（敏感数据）与新外部 API 调用，需负责人确认收件人范围、加密存储与保留策略，并在非生产飞书应用验证。

### 4.2 数据源决策门禁（必须遵守）

依据 `docs/delivery/backend-data-source-decision-gate.md`：只读证据 → 接口数据源决策 → 必要负责人确认 → PRP → 实现。`NEED_OWNER_DECISION` 未解决前不得写接口代码。本设计涉及的新增/变更接口，至少需要以下决策文件（本任务只提出，不创建/不批准）：

1. `docs/data-sources/decisions/notification-metrics-catalog-decision.md`（P1 前置）：覆盖 `GET /pages`、`GET /metrics` 及**通知用途**的指标读取。
   - 注册表元数据：`NEW_SYSTEM_OWNED`（代码常量，随版本发布）。
   - **必须为“通知用途”单独做数据集分类**，不得直接引用排除通知推送的决策：`pmc-purchase-board-decision.md:12,24` 明确“本期只做状态，不推送/不含通知推送”，只能作为字段/血缘证据，不能作为通知用途的批准；`data-pages-daily-sales-listing-order-profit-decision.md` 为 `READY_FOR_PRP` 但同样未覆盖通知阈值/外发；`wfs-fee-anomaly-auto-detection-decision.md` 仅批准检测/建案实现，不批准通知。
   - 每个指标逐项列：`authority_table`/字段/写入方/公式/时区/币种/新鲜度/唯一键/权限键（canonical）/阈值口径/负责人确认记录。
   - 接口总体状态：只有被接口返回的所有数据集均已 `READY_FOR_PRP` 时才是 `READY_FOR_PRP`；当前无指标满足，故 catalog 决策在负责人确认前整体为 `BLOCKED_BY_OWNER_DECISION`，`/pages` 返回空。
2. `docs/data-sources/decisions/notification-metrics-runtime-decision.md`（P2 前置）：覆盖规则级激活、事件 outbox、状态表、投递、个人发送、收件人目录/群白名单、审计。
   - 规则激活/outbox/状态/投递/白名单/审计：`NEW_SYSTEM_OWNED`（新系统产生并维护，需审计/版本/回滚）。
   - 指标事件源：逐指标列 `authority_table`/写入方（含 `auto_refresh.py`/`overrides.py`/`scripts/refresh_pmc_purchase_dws.py` 等全部写入方）/字段/公式/时区/币种/新鲜度/唯一键。
   - 飞书群/个人外发：外部 API；参考 `notification-purchase-plan-failure.md`（该决策只批准 `lingxing / purchasePlanList / primary` 的 V2 试点与合成验证，不覆盖个人发送与其他指标）。个人发送、群白名单、其他指标外发需负责人单独批准，且不得用生产凭据做验证。
   - legacy 连接器管道（`/notifications/queue` + `dispatch_pending`）是否继续作为外发路径、是否退役，需在运行决策中明确并获负责人确认。
   - 既有 `notification-purchase-plan-failure.md` 不需修改，除非试点行为变化。

每个指标在注册表中的 `decision_ref` 必须指向已存在且仍有效的决策；`NEED_OWNER_DECISION` 指标不进入接口，避免以“聚合接口整体 blocked”掩盖差异（门禁禁止用 `MIXED` 掩盖数据集差异，要求逐项分类）。

## 5. 前端交互

目标位置：`设置 → 业务配置 → 通知规则`（`frontend/src/pages/settings/BusinessConfigPage.tsx:344` 的 `notifications` tab，现 `NotificationRulesPanel.tsx`）。

### 5.1 新增/编辑规则主流程

1. 点击“新增规则”→ 编辑弹窗“基本信息”：
   - **业务页面**下拉：选项来自 `GET /pages`，只包含已实现且有 `READY_FOR_PRP` 指标的页面；显示页面中文名与指标数量。无可用页面时（当前决策批准前即如此）下拉禁用并展示空态“暂无可配置预警的业务页面，需先完成通知用途的数据源决策”。
   - **预警指标**下拉：随页面选择加载 `GET /metrics?page_key=...`；显示指标名与单位；未选择页面时禁用；页面无指标时显示“该页面暂无已批准预警指标”。
   - 选择指标后自动带出：条件字段（按 `condition_fields` 生成条件编辑器）、默认条件（如 `逾期天数 > 0`，并建议以 `stage_code` 限定纳入范围）、适用范围字段（`scope_fields`）、单位/时间语义/新鲜度/触发频率说明；切换指标需提示会重置条件、恢复条件、分支、收件人与策略（参考现有 `changeEvent`，`NotificationRulesPanel.tsx:249-260`）。
2. “触发条件”页：条件编辑器字段列表只来自该指标的 `condition_fields`；运算符按 `kind` 过滤（复用 `OP_OPTIONS` 与现有控件，`NotificationRulesPanel.tsx:42-48,99-161`）；数值带单位后缀；枚举使用 `enum_values`。P2 仅支持主条件，恢复阈值/分支在编辑器隐藏并说明“暂不支持”，避免保存了却不生效。
3. “通知对象”页：数据来自**新收件人目录接口**（§4.1），群多选（白名单群）+ 指定人员多选（`enabled && mapped` 的加密映射人员）；不展示 live 目录人员；动态负责人 P2 不展示（或禁用并说明“暂不支持”）；空态分别说明“暂无已获批飞书群（需超管在白名单中登记）”/“暂无已映射员工”，错误态显示加载失败并提供重试，参考 `ReceiverEditor`（`NotificationRulesPanel.tsx:62-97`）。
4. “发送策略”页：频率由指标 `trigger_cadence` 给出只读说明（如“源表刷新事务内评估；兜底轮询间隔待定”）；用户可填冷却、日上限、免打扰（P2 支持项）；`immediate/daily/aggregate`、升级、恢复通知等若 P2 未支持，显示“暂不支持”并禁用。
5. “通知内容”页：模板变量只允许该指标 `condition_fields` 的键、`event_key`、`message`；预览使用示例值，明确“示意预览，不发送”。
6. 保存：`POST`/`PUT` 发送 `page_key`、`metric_key`、`event_key`、条件、范围、收件人、策略；后端按注册表校验；成功后列表显示“草稿”。**P1 不提供启用按钮**，规则列表/编辑页显示提示“预警规则运行能力尚未启用，当前仅保存草稿”（对应后端 `NOTIFICATION_METRICS_DISABLED` / `NOTIFICATION_METRIC_PRODUCER_UNAVAILABLE`）。
7. P2 起：规则列表显示状态标签（草稿/已启用/已暂停）、当前激活版本；超管可“启用（锁定 V{n}）”“暂停”，操作前二次确认，成功后刷新列表与发送记录；修改已启用规则后提示“修改生成新版本，需暂停后重新启用生效”。

### 5.2 旧规则、legacy 管道与 V2 试点

- 旧草稿（无 `metric_key`）继续用现有 `/fields` 与“业务事件”展示，可查看/复制/模拟；新建规则不再从旧事件列表选择未实现事件，避免继续产生无生产者的规则。
- V2 试点面板（`NotificationPilotPanel.tsx`）保留在规则列表下方，仅处理 `sync_failed` 采购计划；文案与行为不变。
- legacy 连接器入口（若前端仍有暴露，如服务配置中的通知路由/队列）在 P2 按负责人决策标注“旧手工通道”或隐藏；本设计不改其后端行为。

### 5.3 错误与空态

| 场景 | 前端表现 |
|---|---|
| `/pages` 加载失败 | 页面级错误提示 + 重试；不展示本地回退指标 |
| 无已批准页面/指标（当前即空） | 下拉禁用 + 空态说明；不展示未批准指标或占位库存页 |
| 403 无权限 | “当前账号无权限配置预警规则”（隐藏/禁用新增与启用按钮；后端仍校验） |
| 422 注册表校验失败 | 定位到条件/字段错误，显示后端错误码对应文案（如字段未登记、运算符不支持、页面与指标不匹配） |
| 422 收件人未获批/未映射 | “所选飞书群未获批，请联系超管加入白名单”/“所选人员未完成飞书映射” |
| 409 开关未开/无生产者 | 保存草稿成功但启用失败时提示“运行能力未启用，草稿已保存”；不自动重试 |
| 409 版本变化/需先暂停 | 提示“规则版本已变化，请刷新后重试”/“请先暂停当前激活版本”并刷新列表 |
| 409 试点/新链路互斥 | 提示“该规则正由采购计划试点启用，请先暂停试点” |
| 加载中 | 下拉 loading、保存按钮 loading、防重复提交 |

## 6. 分阶段实施建议与验收

### P1：通知用途 catalog 决策 + 注册表 + 引擎扩展 + 编辑器

- 范围：新建 `notification-metrics-catalog-decision.md` 并获负责人确认；新增注册表模块与 `/pages`、`/metrics` 接口；`RuleSpec` 兼容扩展、engine 字段解析改造（§2.2）与注册表校验；规则编辑器改为“业务页面→预警指标→自动带出字段”；保留旧草稿与试点。
- 首批候选页面/指标：`pmc_purchase_board` / `pmc_purchase_board.overdue_purchase_order`，**在通知用途决策批准前保持 `NEED_OWNER_DECISION`**，`/pages` 返回空、编辑器空态。
- 前置：catalog 决策中为通知用途单独分类并获负责人批准（含时区/业务日、阶段纳入范围、阈值口径、新鲜度阈值）；PRP 批准。
- 验收：
  1. 决策批准前：`GET /pages` 返回 `[]`；`GET /metrics?page_key=pmc_purchase_board` 不返回未批准指标；前端空态正确；库存 4 页不出现。
  2. 决策批准后：`/pages` 只返回有 `READY_FOR_PRP` 指标的页面；`/metrics` 返回批准指标及字段；`permission_key` 为 canonical 页面键；无该权限用户看不到指标；调用接口的权限按 `page:settings:fee-rules:view` 生效。
  3. 规则保存：引用未登记字段/运算符/指标、页面与指标不匹配、`NEED_OWNER_DECISION` 指标均 422；旧草稿读取/保存/模拟行为不变；试点 0123 相关测试通过；`metric_alert` 规则保存/读取/模拟/渲染测试通过；隔离脚本回滚测试通过（含旧版 `/rules` 不报 `RULE_STORAGE_CORRUPT`、legacy `/templates` 不列出隔离规则）。
  4. 前端：选页面→选指标→条件字段与默认条件自动带出；切换指标重置条件；无页面/无指标空态；加载失败错误态；不展示未批准指标；页面无启用按钮（P1）。
  5. 文档与门禁：API 文档、SOP/帮助、数据源决策引用更新；实现交付的测试使用隔离测试库，不连接生产库、不调用外部 API、不修改 `old-system`；本设计任务本身未改业务代码、未提交。
- 说明：本设计任务只产出文档；实现交付的提交、测试与验收由工程师在批准后的 PRP 中完成。

### P2：规则级启用 + 个人发送 + outbox

- 范围：迁移（新表，独立于 0123）；规则级激活/暂停/版本锁定/追加式审计；事件 outbox、状态表与强制补扫（先接采购看板指标，覆盖全部 DWS 写入方）；群 + 个人 open_id 投递；收件人目录与群白名单；开关默认关闭与观测记录；投递记录查询。
- 前置：`notification-metrics-runtime-decision.md` 完成并获负责人批准；catalog 决策已批准；PRP 批准；个人发送、群白名单与非生产飞书验证获授权。
- 验收：
  1. 合成采购看板事件：刷新→事务内 outbox→状态指纹去重→规则评估→群/个人投递记录→模拟飞书回执；同一状态重复刷新不重复发送；状态变化产生新事件；**A→B→A 三次刷新产生三条事件且 B→A 不被吞**；同对象并发刷新/补扫重放时冲突不推进状态表、不产生重复事件；暂停后待投递标 `blocked`；**暂停-重激活后旧激活遗留的 pending 事件（`observed_at < 新 activation.activated_at`）不补发、标 `cancelled`/`suppressed` 记 `BEFORE_ACTIVATION`**；版本修改后须暂停再激活；审计表记录完整且无更新/删除路径。
  2. 强制补扫：人为跳过 emit 的 DWS 刷新（含 `overrides.py` 与脚本路径）在下一 tick 被水位补扫补齐；outbox 与 DWS 同事务回滚时无孤立事件。
  3. 权限与收件人：激活/暂停/投递查询仅超管；非超管 403；开关关闭时 tick 不外发、激活 409；收件人目录不返回 open_id、不返回 live 目录人员；未获批群返回 `NOTIFICATION_GROUP_NOT_APPROVED`；个人发送只接受 `ou_` 格式且日志无 open_id。
  4. 试点回归：`/pilot` 全部行为与 0123 数据不变；同一规则不能同时在新旧链路激活；legacy `/notifications/queue` 行为不变且新指标不接入；迁移降级在存在审计/事件/投递时拒绝。
  5. 合成验收不使用生产凭据；不连接生产库；定向测试与前端测试通过。

### P3：扩页面/指标与迁移

- 范围：按负责人逐项批准把 Listing、每日销售、订单利润、WFS 费用异常、产品管理等候选指标改为 `READY_FOR_PRP` 并接入生产者；重复提醒、时间桶、动态负责人、分支/升级/恢复通知等策略能力按需实现；试点迁移方案 A/B 与 legacy 管道去留决策后执行；评估是否把运行开关迁入数据库配置。
- 验收：每个新增指标有独立通知用途数据源决策/血缘/权限/新鲜度/幂等键与合成测试；未批准指标仍不展示；生产开关单独审批；旧试点退役/保留有审计与回滚说明。

## 7. 需负责人确认的问题

1. **库存口径**：库存预警是否要建设 4 个占位页及其 API（新页面/新 API 需 PRP）？若只做预警，读 `fact_walmart_listing_inventory_daily` 日快照还是 `mart_listing_management_current` 当前态？WFS 可售“<5 视同断货”的口径是否沿用 8088？`days_to_stockout` 日销基数用 7 天还是 30 天有货日均？`inbound_quantity` 由哪个模块维护？（当前均为 `NEED_OWNER_DECISION`）
2. **通知用途数据源决策**：是否同意新建 `notification-metrics-catalog-decision.md` 与 `notification-metrics-runtime-decision.md`，并在 catalog 决策中为“通知用途”单独分类（不复用排除通知的采购看板结论）？是否认可当前所有指标先保持 `NEED_OWNER_DECISION`、`/pages` 返回空？
3. **首批页面与指标**：是否同意 P1 候选为 `pmc_purchase_board.overdue_purchase_order`（仅采购单阶段：`stage_code in [S2,S3,S4]`，S2=采购单待下单、S3=已下单未到货、S4=部分到货；是否再限定为仅 S3/S4 待到货？待采购计划是否另设基于 `dwd_purchase_plan` 的指标）？后续页面优先级（Listing / 每日销售 / 订单利润 / WFS 费用异常 / 产品管理）？各指标阈值由业务负责人给初值，还是只提供指标、阈值由超管配置？
4. **时间语义与新鲜度**：采购看板 `overdue_days` 按刷新时 UTC 日期快照（现状）还是按读取日/北京日历日重算？刷新时区是否统一为 `Asia/Shanghai` 或 `America/Los_Angeles`？`freshness_max_minutes` 取值与数据陈旧时是否静默不发送（记 `unknown`）？状态指纹模型下重复提醒的时间桶粒度与“重新进入异常”的语义是否按 §2.3 执行？
5. **事件键与生产者**：新指标统一用 `metric_alert` 事件键是否可接受？是否复用旧 `purchase_alert`/`listing_alert` 等声明（当前无自动生产者）？事件生产者挂在源表刷新事务内 + 强制 Celery tick 补扫，还是需要独立调度任务？outbox/状态表/投递表/审计表是否同意新增迁移（独立于 0123）？
6. **收件人范围**：是否允许个人 `open_id` 私聊（仅超管配置、只从加密映射选择、不落库明文 open_id）？群白名单由谁审批维护？是否允许动态业务负责人（SKU/店铺负责人）以及其归属解析口径？个人发送是否需要在非生产飞书应用验证后才可进入 PRP？
7. **legacy 管道与试点**：`POST /api/business-rules/connectors/notifications/queue` + `dispatch_pending` 保持现状、隐藏入口还是退役？V2 试点是退役迁移到规则级，还是长期保留？
8. **生产开关与审计**：新链路是否沿用“默认关闭、仅 dev/test/staging 可开、生产需单独批准”？生产启用前需要哪些验证（合成/试点群/试发限额）？运行开关是否保持环境变量（部署变更单审计）还是迁入数据库配置表（页面切换+审计）？审计表保留期？
9. **旧规则处理**：新规则编辑器不再展示未实现的旧事件（广告、审批、AI、财务、物流、采购异常、销售异常等）是否可接受？旧草稿是否保留只读/可模拟？
10. **权限键**：通知规则目录接口继续用 `page:settings:fee-rules:view`（现策略），还是改为 `page:settings:business-config:view` 或新增 canonical 动作键（需在 `permission_policy_v2.py` 增加显式 `RequestPermissionRule`）？

## 8. 证据索引（文件与行号）

| 主题 | 证据 |
|---|---|
| 4 个库存占位页 / 路由兜底 | `frontend/src/config/navigation.ts:147,236,237,434`；`frontend/src/router/routes.tsx:183-257`（`ComingSoonPage` L256）；`frontend/src/pages/ComingSoonPage.tsx:1-25` |
| 已实现页面映射 | `frontend/src/router/routes.tsx:186-225`；`backend/app/modules/data_pages/registry.py:36-94`；`backend/app/core/permission_policy_v2.py:128,135,142,177,183` |
| canonical 权限与 legacy 映射 | `backend/app/core/permission_policy_v2.py:128,135,142,177,183,253-258,262-329`；`backend/app/modules/iam/permission_catalog_v2.py:251,470-488`；`backend/app/core/permissions.py:36-42,67-72`；`backend/app/modules/notification_rules/router.py:33-40` |
| 采购看板权威表/字段/唯一键/阶段 | `backend/app/modules/pmc_purchase/gate3_models.py:56,95-102,223-241,252-294,305-323`；`backend/app/modules/pmc_purchase/calculations.py:72,92-93,423-470,474-519`；`backend/app/modules/pmc_purchase/service.py:55,78-80,236-249,255-266,361-387`；`backend/app/modules/pmc_purchase/repository.py:274-286`；`backend/app/modules/pmc_purchase/refresh.py:361-371,411-435,714-723`；`docs/api/pmc-purchase-api.md:40-46,78-88`；`docs/data-registry/DATA_INTERFACE_REGISTRY.md:285-288` |
| 采购看板写入方/时间语义 | `backend/app/modules/pmc_purchase/refresh.py:303-326,860,926,1080-1081`；`backend/app/modules/pmc_purchase/auto_refresh.py:26,35`；`backend/app/modules/pmc_purchase/overrides.py:138-156`（`refresh` 调用 L141）；`backend/scripts/refresh_pmc_purchase_dws.py:3,33,60`；`backend/app/modules/integration_sync/handlers/lingxing_pmc_purchase_sync.py:257` |
| 采购看板决策状态（不含通知） | `docs/data-sources/decisions/pmc-purchase-board-decision.md:5,12,13,15,24,146,150`；`docs/data-sources/decisions/pmc-purchase-group-decision.md:9,48,70-76` |
| Listing 权威表/合并/写入方 | `backend/app/modules/data_pages/models.py:151-227,848-917`；`backend/app/modules/walmart_monitor/models.py:147-201`（无 `wfs_available_quantity`）；`backend/app/modules/walmart_monitor/projection.py:78-80,154,180`；`backend/app/modules/data_pages/repository.py:117-182,1142,1155,1419-1478,1752`；`backend/app/modules/data_pages/service.py:1253-1359`（`wfs_available_quantity` L1349）；`backend/app/modules/integration_sync/data_pages_real_sync.py:81-128,950-1011,1698-1713`；`docs/data-sources/decisions/data-pages-daily-sales-listing-order-profit-decision.md:3,102,110,123,833` |
| 每日销售/订单利润写入方 | `backend/app/modules/data_pages/models.py:629-747,750-816`；`backend/app/modules/integration_sync/data_pages_business_rules_v2.py:573,689,1227,1383-1426`；`backend/app/modules/integration_sync/data_pages_mart_refresh.py:46-87`；`backend/app/modules/data_pages/registry.py:42,49,61,68-72` |
| WFS 费用异常 | `backend/app/modules/warehouse_wfs/models.py:166-331,334-403`；`backend/app/modules/warehouse_wfs/anomaly_detection.py:95,264-296`；`backend/app/modules/warehouse_wfs/auto_case_writer.py:30,92,121,201`；`backend/app/modules/warehouse_wfs/detection_pipeline.py:55`；`backend/app/modules/warehouse_wfs/service.py:1153-1158`；`backend/app/modules/warehouse_wfs/router.py:39-62`；`docs/data-sources/decisions/wfs-fee-anomaly-auto-detection-decision.md:3,11-30` |
| 产品管理字段/写入方/新鲜度 | `backend/app/modules/product_management/models.py:198,256-338`；`backend/app/modules/product_management/calculations.py:73-75,258-273`；`backend/app/modules/product_management/repository.py:733`；`backend/app/modules/product_management/schemas.py:310`；`backend/app/modules/product_management/router.py:71-72,107,129-130`；`backend/app/modules/product_management/service.py:660,688,879,995,1000,1005`（`_recalculate_one` 写入）；`backend/app/modules/sku_detail/models.py:277-331`；`backend/app/modules/integration_sync/data_pages_mart_refresh.py:61`（`dws_sku_base_profile_current`） |
| 通知规则 API/权限/能力边界 | `backend/app/modules/notification_rules/router.py:33-40,54-160,175-271,274-353,356-457`；`backend/app/core/permissions.py:67-72`；`backend/app/core/permission_policy_v2.py:253-258` |
| 引擎字段/规则校验/纯评估/渲染 | `backend/app/modules/notification_rules/engine.py:13-106,112-225,228-268,285-346,349-366` |
| V2 试点单槽/激活/暂停/投递 | `backend/app/modules/notification_rules/pilot_router.py:19-118`；`runtime_service.py:36-54,83-106,115-144,166-285,301-316`；`runtime_repository.py:40-103,105-115,127-177`；`backend/alembic/versions/20261217_0123_notification_pilot.py:15-73`；`PRPs/notification-purchase-plan-v2.md:3-25`；`docs/api/notification-purchase-plan-pilot.md:1-20` |
| 试点数据源决策 | `docs/data-sources/decisions/notification-purchase-plan-failure.md:1-13` |
| 通知 Tick / Celery | `backend/app/modules/business_connectors/tasks.py:19-29`；`backend/app/celery_app.py:21,147-148`；`docs/architecture/BUSINESS_CONFIG_V2_FEISHU_AI_DELIVERY.md:22,44,50` |
| 收件人 live 目录/加密映射/群发送 | `backend/app/modules/notification_rules/live_targets.py:26-82,85-118`；`backend/app/modules/notification_rules/router.py:196-271,274-353`；`backend/app/modules/iam/feishu_service.py:157-181,183-247` |
| legacy 连接器事件/默认关闭/模板读取 | `backend/app/modules/business_connectors/router.py:35-44,82-86,229-236,486-488,640-732,735-793`；`backend/alembic/versions/20261025_0059_business_connector_control.py:164-177` |
| 数据源决策门禁 | `docs/delivery/backend-data-source-decision-gate.md:37-47,69-106,127-152,186-204,229-238` |
| 前端通知规则编辑器现状 | `frontend/src/pages/settings/NotificationRulesPanel.tsx:17-50,62-161,169-317,344-468`；`frontend/src/api/notificationRulesApi.ts:1-148`；`frontend/src/pages/settings/BusinessConfigPage.tsx:344`；`frontend/src/pages/settings/NotificationPilotPanel.tsx:1-113` |

### 未核实项 / `NEED_OWNER_DECISION` 清单（F-13）

- 各指标的**通知用途**数据源决策均不存在（catalog/runtime 待建）→ 全部指标 `NEED_OWNER_DECISION`。
- 采购看板 `overdue_days` 的业务时区、业务日、是否按读取日重算、刷新 `today` 的时区口径无代码证据（`refresh.py:308,326` 默认 UTC 日期，`service.py:80` 用 `date.today()`）→ `business_timezone`/`business_date_field` 标 `NEED_OWNER_DECISION`。
- 各指标 `freshness_max_minutes` 未定 → 标 `NEED_OWNER_DECISION`，不得写死示例值。
- 采购看板 `dws_purchase_board` 仅含采购单阶段 S2/S3/S4（S0/S9/UNKNOWN 为 0）；是否把待采购计划（`dwd_purchase_plan`，`/plans/pending`）另设指标、S2 待下单是否纳入预警、阈值口径 → 待负责人确认。
- `mart_listing_management_current` 的 `buybox_status`/`is_hijacked`/`inbound_quantity` 为业务维护列，仓库中未见自动写入路径 → 待确认（`mart_walmart_monitor_listing_current` 的 `buybox_status`/`is_hijacked` 由 `walmart_monitor/projection.py:78-80` 写入，不是业务维护列）；`wfs_available_quantity` 当前态（`mart_listing_management_current`）vs 日快照（`fact_walmart_listing_inventory_daily`）口径 → 待确认。
- 产品管理 `root_missing_codes` 为 API 计算字段、`dws_sku_base_profile_current.missing_fields_json` 的用途与是否可作预警条件 → 待确认。
- WFS 案件 `data_freshness_status` 为查询计算值（`service.py:1153-1158`）、通知是否按 `detected_at`/`evidence_status` 生成 → 待确认。
- legacy 连接器管道去留、群白名单审批人、个人 `open_id` 外发授权、开关审计方式、审计保留期、重复提醒语义 → 待负责人确认（§7）。

> 本设计任务未连接数据库、未调用外部 API、未修改业务代码或 `.env`、未提交；实现交付的测试须使用隔离测试库，不连接生产库、不调用外部 API、不修改 `old-system`。
