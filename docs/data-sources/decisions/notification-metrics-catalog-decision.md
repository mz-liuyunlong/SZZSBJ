# 通知指标目录 P1 数据源决策

- 版本：P1 v1，2026-12-18。
- 调查/记录：架构师；批准人：项目负责人（本次用户直接执行指令，按任务授权落盘，非 AI 代签）。
- 接口总体状态：`READY_FOR_PRP`，仅限唯一采购逾期指标的目录、草稿、合成模拟与隔离验证。
- 本期数据集含 NEED_OWNER_DECISION：否。其他 11 个候选指标、生产新鲜度与运行期数据消费属于明确排除的后续范围，保持待决。
- 后续 PRP：`PRPs/notification-metrics-catalog.md`。

## 负责人决定与授权来源

2026-12-18 本次用户直接指令批准：基于 `feature_notice` 的 `f04cf538fe59ee2283a718ce36c8ae7c6fabf3b5`，建立 P1 专用工作树，完成唯一采购逾期指标目录、metric_alert 草稿/版本恢复/合成模拟、现有通知规则页面、隔离迁移及事务回滚，并验收 CAP-01～04 / P1-01～14，全流程投递 0。本记录将已有授权持久化，不扩大授权。

该决定覆盖 catalog CD-01/02/03/04/05/07/08/09/10/11 的本期适用项及 P1 PRP、本地实施和隔离验证；覆盖创建专用工作树这一 Git 操作。D-01 沿用看板生效阈值、默认 `overdue_days > 0`；D-02 普通刷新 UTC 快照、`business_date_field=null`、不按读取日重算。D-03 / CD-06 / CD-12 的 1560 分钟未批准，保持候选，注册表/API 的 `freshness_max_minutes=null`。合成测试参数独立，不宣称为生产阈值。真实生效阈值取证、刷新成功/覆盖/延迟、历史 as_of 的补扫识别留 P2 自动发送放行；不阻塞本期纯配置与合成评估。

约束与退出：无生产数据库、无真实业务 API、无外发、无生产迁移/部署，无旧系统访问；不修改 `.env`。本次不批准其他 11 指标、P2 运行时或 P3。批准仅是本地实施，不代表已经实现、通过测试或上线。

## 前置调查

| 项 | 证据与结论 |
|---|---|
| 旧页面 | 无旧系统页面；现有设置→业务配置→通知规则，复用 NotificationRulesPanel |
| 旧 API / 文件 | 新系统 notification_rules/router.py 的空后缀 CRUD、/fields、/simulate、版本恢复；不是 /rules 子路径 |
| 读取表 | 目录只读代码注册表；草稿读 biz_notification_templates 的 nr2_ 文档；不读 DWS 业务行 |
| 表写入方 | 草稿既有保存服务；隔离专用维护服务；DWS 既有 pmc_purchase/refresh.py（仅血缘参考） |
| cron / 外部 API | 本期无新增；采购原有领星 RAW→ODS→DWD→DWS 链路仅作血缘依据 |
| 人工写库 | 本期只允许隔离合成库的草稿和维护操作；DWS 人工覆盖/脚本不在本期执行 |
| 外部重新获取 | 既有 REBUILD_SYNC 链路可获取，P1 不运行、不在 route 中请求外部源 |
| 少量配置 | 注册表代码常量，代码评审发布；规则版本复用已有文档 |
| 短期策略 | 单指标目录、草稿、合成模拟、最小隔离表 |
| 长期策略 | 同一注册表；后续指标逐项另批，运行时另立 P2 决策 |

## 数据集、分层及权威

| 数据集 | 分类 | 层/粒度 | 写入与读取 / 保留 |
|---|---|---|---|
| 注册表元数据 | NEW_SYSTEM_OWNED | L5 受控定义；一项/指标 | 代码评审写；目录和引擎读；随版本保留 |
| dws_purchase_board 字段血缘 | REBUILD_SYNC | L9 采购单明细快照 | 原采购刷新写；本期接口不读业务行；上游领星为来源 |
| biz_notification_templates nr2_ 文档 | NEW_SYSTEM_OWNED | 业务配置，一规则/行 | 既有管理入口写；历史最多25版，非合规审计 |
| ops_notification_rule_quarantine | NEW_SYSTEM_OWNED | L12 隔离操作记录，一次规则隔离/行 | 受控维护服务写；保留原行、actor/reason/version；未恢复资料拒绝 downgrade；无自动清理 |
| ops_notification_rule_maintenance | NEW_SYSTEM_OWNED | L12 持久维护门禁，一行 control_key | 0124 创建，初始 maintenance_on=false；只由隔离维护命令同事务更新；阻止新 metric 草稿写入/更新/恢复；downgrade 在 maintenance_on=true 时失败关闭 |

无旧库迁移、无双写、无 RAW 在线读取、无新外部来源。隔离合成数据为 L19 验收夹具，不流入业务接口生产数据源。

## 字段字典与血缘（Approved 仅限本期）

所有目录字段来自受控注册表、无运行期转换；owner 为项目负责人，first_supported_module=notification_rules，证据为本决策与 PRP。名称采用 lower_snake_case；无金额字段、无币种转换、无身份推导、无文本翻译/清洗。十二步标准化中：源捕获/名称/类型/空值/枚举/单位/时区/DQ/血缘按下表；文本清洗、币种转换和跨源身份映射不适用（代码常量与原样合成输入）。

| 字段 | 类型/空值 | 含义、来源与规则 |
|---|---|---|
| page_key / metric_key / event_key | 非空 string | pmc_purchase_board / pmc_purchase_board.overdue_purchase_order / metric_alert；唯一绑定 |
| label / description / page_label | 非空 string | 元数据中文显示；不含真实人员/群标识 |
| permission_key / page_permission_key | 非空 string | page:pmc:purchase-board:view；目录还需 page:settings:fee-rules:view |
| metrics_count | integer >=0 | 当前调用者可见且获批的指标数 |
| condition_fields | object[] | key,label,kind,operators,unit,enum_values,default_op,default_value；类型与白名单一致 |
| overdue_days | number，合成缺值→unknown | DWS 同名列，单位 day；默认 gt 0，不重算阈值 |
| stage_code | enum，缺值→unknown | DWS 同名列；S2/S3/S4 纳入，S0/S9/UNKNOWN 不命中；S4 依生效 arrival_ratio，非硬编码50% |
| wfs_not_ready | bool，缺值且被条件引用→unknown | DWS 同名列；只允许 eq |
| store_attributed | bool，必需事实缺值→unknown | DWS 同名列；true 为硬准入，不给用户放宽 |
| scope_fields | object | store→store_id、sku→sku、owner→owner_uid、item_id→item_id；只缩小，拒绝表名/来源账号 |
| business_timezone / business_date_field | UTC / null | 刷新快照，无 business_date 列 |
| freshness_field / freshness_max_minutes | calculated_at / null | 生产容忍上限未批准；合成 T 不进入注册表 |
| aggregation / unit | row / day | 采购单明细级别，无聚合或金额 |
| object_key_fields | string[] | source_account_ref,order_sn,order_item_id,plan_key；标识保留字符串（plan_key 可空字符串） |
| state_key_fields | string[] | stage_code,overdue_days,wfs_not_ready,threshold_days,due_date,remaining_quantity；覆盖可变条件字段；只声明，不启用生产指纹 |
| trigger_cadence / dedup_key | string | after_refresh / {metric_key}:{object_key}:{state_seq}:{state_fingerprint}；P2 描述元数据，不启动事件 |
| status / decision_ref | string | READY_FOR_PRP / 本决策路径，只表达本期获批口径 |
| authority_table / authority_fields | string / string[] | dws_purchase_board / overdue_days,stage_code,wfs_not_ready,store_attributed,threshold_days,due_date,remaining_quantity,store_id,sku,owner_uid,item_id,order_sn,order_item_id,plan_key；仅字段血缘元数据，P1 不读业务行 |

字段证据：pmc_purchase/gate3_models.py，calculations.py 的 _overdue/classify_order_stage，refresh.py 的 _active_rule 与 DWS 写入；阈值来自 rule_purchase_thresholds，DWS rule_version 核对生效版本。真实值未读取。缺事实保持 unknown，类型错误不得默默当零。

## 排除项与风险

其余候选（pending_purchase_plan、cycle_unstable、Listing三项、每日销售两项、订单利润两项、WFS费用、产品计算不完整）均 NEED_OWNER_DECISION，不返回/不保存/不模拟。4个库存占位页不登记。

P2 未决项：实际阈值行证据、1560 是否批准、触发 run/实际输入版本/刷新结果的关联、覆盖与延迟、历史 as_of 可识别性。旧项目笔记 v1.5 的“全部阻塞/待签”是历史准备状态，本次仅按上述直接指令缩限解锁 P1；不篡改原笔记的审批记录。

## P1 本地实现记录（2026-12-18）

实现方 t3/t4 已在 P1 独立工作树交付：`metric_registry.py` 只读注册表与 `GET /pages`、`GET /metrics`；
`RuleSpec` 的 `page_key/metric_key` 扩展与 422 `NOTIFICATION_METRIC_*`；三态合成模拟（含 `delivery_count`、
`reason`、`rendered`）；0124 隔离迁移与 `ops_notification_rule_quarantine`/`ops_notification_rule_maintenance`；
`scripts/notification_rule_quarantine.py` 的 status/begin-maintenance/end-maintenance/quarantine/restore；
现有通知规则面板目录/草稿/模拟/帮助入口与前端 API 文档模块。
**t8 最终集成记录（2026-12-18）：** t6 独立验收 CAP-01～04 4/4 PASS、P1-01～14 14/14 PASS；
t7 F-01 blocker 经 t9 修复、t11 独立复跑（89 passed）与 t10 复审 verdict=pass 关闭；t8 完成本地集成复核。
未提交、未创建 PR、未合并、未部署、无生产证据。详细状态与限制见
`docs/delivery/notification-metrics-catalog-acceptance-matrix.md` 与 `docs/delivery/notification-metrics-catalog-handoff.md`。
