# 通知指标目录与草稿 API（P1）

- 日期：2026-12-18
- 状态：**T14 最终状态：Codex 复审 T13 后新发现 F-09（Blocker）/ F-10（High）/ F-11（Medium）→ t1 修复 → t2 verifier 独立联合验收 → t3 reviewer 独立复审 verdict=pass → F-09～F-11 全部 CLOSED。CAP-01～04 4/4、P1-01～14 14/14 PASS。** 上一轮 t12 的 F-01～F-08 仍 CLOSED（历史见 §10）。本地交付，未合并/未部署，不是生产发布结论。
- 数据源决策：`docs/data-sources/decisions/notification-metrics-catalog-decision.md`（P1 范围 `READY_FOR_PRP`）。
- 施工契约：`PRPs/notification-metrics-catalog.md`。
- 交互 SOP：`docs/sop/notification-metrics-catalog.md`；页面右上角帮助入口 `/help/notification-metrics-catalog.html`。

## 1. 位置、边界与数据来源

页面：设置 → 业务配置 → 通知规则（现有 `BusinessConfigPage` 通知 tab → `NotificationRulesPanel`）。

本期唯一获批指标：`pmc_purchase_board.overdue_purchase_order`。目录只读代码内注册表
`backend/app/modules/notification_rules/metric_registry.py`；草稿仍存
`biz_notification_templates` 的 `nr2_` 文档；隔离维护使用
`ops_notification_rule_quarantine` 与 `ops_notification_rule_maintenance`（迁移 0124）。
目录和模拟不读取 `dws_purchase_board` 业务行，不连接外部 API，不发送消息，不写投递记录。

P1 不提供启用/激活入口。新指标规则提交 `enabled=true` 在数据库写入前返回 409。
其余 11 个候选指标不返回、不保存、不模拟。1560 分钟仍为候选，`freshness_max_minutes` 返回 `null`。

所有路由前缀：`/api/business-rules/notification-rules`。成功返回统一 envelope
`{success,data,error,meta,request_id}`；目录 `meta=null`、`request_id` 存在。无分页、无排序参数。

### API 文档页面与访问

- 数据中心 → API文档 →「通知指标目录」模块（`frontend/src/pages/data-center/notificationMetricsApiDocs.ts`，注册于 `apiDocsMockData.ts`）。
- 该入口在 `frontend/src/config/navigation.ts` 的页面条目（page.key=`data_center_api_docs`）声明 `permissionKey: 'data_center.api_docs.view'`，沿用现有导航权限过滤；不是普通业务用户的入口。API 文档为前端静态 mock 模块，不新增后端接口，不展示真实 token、连接串或人员标识。
- `data_center.api_docs.view` 与业务接口权限是两套控制：读本文档不代表能调目录/指标接口。

## 2. 权限

| 调用 | 权限与行为 |
|---|---|
| `GET /pages`、`GET /metrics` | 路由依赖 `page:settings:fee-rules:view`；逐指标再校验 `page:pmc:purchase-board:view`。缺目录权限→403；仅有目录权限→200、`data=[]`（空目录，不泄露）；两层齐备或通配授权→唯一可见指标 |
| 新规则保存/更新/恢复 | 现有 `write_perm`（`require_super_admin`），并服务端复核 `page:pmc:purchase-board:view`、注册表约束与维护门禁 |
| 模拟 | 现有 `read_perm`，并服务端复核 `page:pmc:purchase-board:view`；无业务写入、无外发 |
| 草稿列表/版本读取 | 现有 `read_perm`；metric 规则逐条复核 `page:pmc:purchase-board:view`，无源权限的 metric 规则不出现在列表/版本读取结果中 |
| 旧 `/fields`、旧草稿编辑/模拟 | 维持原接口与旧 `FIELDS`；`metric_alert` 不加入 `FIELDS` |
| API 文档页面 | 导航键 `data_center.api_docs.view` |

范围 `scope` 只接受该指标 `scope_fields` 的值：`store_id`、`sku`、`owner_uid`、`item_id`（映射自
`store`/`sku`/`owner`/`item_id`）；不接受用户输入表名或来源账号。

## 3. 目录接口

### GET /api/business-rules/notification-rules/pages

- 权限：`page:settings:fee-rules:view`。请求：无参数。
- 只列当前调用者可见且至少有一个已批准指标的页面。返回 `data`：

| 字段 | 类型 | 说明 |
|---|---|---|
| page_key | string | 业务页面键，本期 `pmc_purchase_board` |
| label | string | 页面中文名，本期「采购看板」 |
| permission_key | string | 源页面权限键，本期 `page:pmc:purchase-board:view` |
| metrics_count | integer | 当前调用者可见且已获批的指标数 |

`data=[]` 是合法空态；不提供 `include_unapproved` 参数。

### GET /api/business-rules/notification-rules/metrics?page_key=&lt;page_key&gt;

- 权限：`page:settings:fee-rules:view`，再逐项校验 `page:pmc:purchase-board:view`。`page_key` 为必填 Query（1–120 字符）。
- `page_key` 未知、无可见指标或零获批时 `data=[]`。返回 `data[]` 的每个对象字段：

| 字段 | 类型 | 本期值/说明 |
|---|---|---|
| page_key / page_label | string | `pmc_purchase_board` / 采购看板 |
| page_permission_key | string | `page:pmc:purchase-board:view` |
| metric_key | string | `pmc_purchase_board.overdue_purchase_order` |
| event_key | string | `metric_alert` |
| label | string | 采购看板采购单行逾期天数（待下单/待到货） |
| description | string | 口径说明，含 S2/S3/S4、已归属、逾期 >0、UTC 快照 |
| unit / aggregation | string | `day` / `row` |
| business_timezone | string | `UTC` |
| business_date_field | string\|null | `null`（无该列，不按读取日重算） |
| freshness_field | string | `calculated_at` |
| freshness_max_minutes | integer\|null | `null`（1560 未批准，不生效） |
| trigger_cadence | string | `after_refresh`（仅元数据，P1 不启动事件） |
| state_key_fields | string[] | stage_code, overdue_days, wfs_not_ready, threshold_days, due_date, remaining_quantity |
| object_key_fields | string[] | source_account_ref, order_sn, order_item_id, plan_key |
| dedup_key | string | `{metric_key}:{object_key}:{state_seq}:{state_fingerprint}` |
| permission_key | string | `page:pmc:purchase-board:view` |
| scope_fields | object | `{store:"store_id", sku:"sku", owner:"owner_uid", item_id:"item_id"}` |
| condition_fields | object[] | 仅 `overdue_days`、`stage_code`、`wfs_not_ready`，见下表 |
| status | string | `READY_FOR_PRP` |
| decision_ref | string | `docs/data-sources/decisions/notification-metrics-catalog-decision.md` |
| authority_table | string | `dws_purchase_board`（只作字段血缘元数据） |
| authority_fields | string[] | overdue_days, stage_code, wfs_not_ready, store_attributed, threshold_days, due_date, remaining_quantity, store_id, sku, owner_uid, item_id, order_sn, order_item_id, plan_key |

`condition_fields[]` 字段（`key,label,kind,operators,unit,enum_values,default_op,default_value`）：

| key | kind | operators | 默认/枚举 |
|---|---|---|---|
| overdue_days | number | gt,gte,lt,lte,eq,ne,between | unit=day；default_op=gt，default_value=0 |
| stage_code | enum | eq,in,not_in | enum_values=S2,S3,S4,S9,S0,UNKNOWN；default_op=in，default_value=[S2,S3,S4] |
| wfs_not_ready | bool | eq | 无默认 |

响应中**没有** `hard_admission_fields`。硬准入事实固定为 `stage_code ∈ {S2,S3,S4}`、
`store_attributed = true`、`overdue_days > 0`，由服务端在自定义条件之前执行；`store_attributed`
不是可选条件字段。

### GET /api/business-rules/notification-rules/fields

旧接口不变：仅返回旧 `FIELDS`，不新增 `metric_alert`。旧草稿的编辑/模拟继续使用它。

## 4. 草稿接口（空后缀 CRUD）

| 方法与路径 | 请求 | 成功 200 的 `data` |
|---|---|---|
| GET `/api/business-rules/notification-rules` | 无 | `[{id,name,event_key,enabled,spec,version,updated_at}]`；`spec` 为 RuleSpec；metric 规则按源页权限过滤 |
| POST `/api/business-rules/notification-rules` | RuleSpec JSON | 已保存的 `StoredNotificationRule`，`enabled=false` |
| PUT `/api/business-rules/notification-rules/{rule_id}` | RuleSpec JSON | 新版本的同形对象，`version` 递增 |
| GET `/api/business-rules/notification-rules/{rule_id}/versions` | 路径 UUID | `[{version,actor,created_at}]`（当前文档的 history 倒序；不含 spec 正文） |
| POST `/api/business-rules/notification-rules/{rule_id}/restore/{version}` | 路径 UUID、整数版本 | 恢复成的新草稿版本；`enabled=false`，重新做注册表/权限/维护门禁校验 |

`StoredNotificationRule` 的 `spec` 形状是 `RuleSpec`：`name`、`event_key`、可选 `page_key`、
可选 `metric_key`、`enabled`、`scope`、`condition`（Expression）、`recovery_condition | null`、
`branches[]`、`recipients`、`group_template`、`personal_template`、`policy`。

- 新 metric 草稿：`event_key` 必须为 `metric_alert`；`page_key` 与 `metric_key` 必须与目录严格一致；
  `condition`、`recovery_condition`、`branches[].when` 中的字段和运算符只可来自目录 `condition_fields`。
  `scope` 的键只可来自 `scope_fields` 的值。`event_key` 不匹配、未批准 metric、page 不匹配、未登记字段、
  不支持的运算符或非法枚举/数值均为 422 的 `NOTIFICATION_METRIC_*` 错误（见 §6）。
- **身份契约（T14 F-09）**：新建 metric 草稿统一使用一个 UUID —— **数据库行 `biz_notification_templates.id` == 公开 rule id（API 响应 `id`）== `event_key` 的 `nr2_` 后缀**（`router.py:198-201,238` INSERT `"id": new_id`）。公开 API 契约不变：`public_rule`/`read_rule` 仍从 `event_key` 的 `nr2_` 后缀取 `id`。修复前经真实 API 新建的草稿可能保留“DB 行 id ≠ `event_key` 后缀”的历史双 UUID 形态；隔离快照校验独立比较 `record.original_id ↔ original_row.id` 与 `record.event_key ↔ original_row.event_key`（+ `rule_version`），不再从 `original_id` 推导 event_key，因此**历史双 UUID 合法行仍可恢复**，真正的身份不一致仍判 `QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH`。
- 新 metric 草稿在写库前检查：`enabled=true` → 409 `NOTIFICATION_METRICS_DISABLED`，且没有写表。
  之后的保存/更新/恢复还要求在 0124 已迁移且维护门禁关闭，否则 409 `NOTIFICATION_STORAGE_UNAVAILABLE`/
  `NOTIFICATION_RULE_MAINTENANCE`。`ops_notification_rule_maintenance` 控制记录缺失或 `maintenance_on`
  非 bool → **409 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（fail closed，不自动重建记录，t12 F-02）**。
- 旧草稿（无 `metric_key`）行为保持：仍按旧 `FIELDS` 校验、保存、版本回读与模拟。
- 草稿版本历史保留 25 条上限的原语义；它不是合规审计。P1 不新增 `ops_notification_rule_audit`。

## 5. 合成模拟

`POST /api/business-rules/notification-rules/simulate`

请求 JSON：`{rule: RuleSpec, samples: [{object_key?: string, facts: object}]}`（最多 300 条样本，默认 `[]`）。
请求内 rule 若是 metric 规则，先按注册表验证并用当前调用者复核 `page:pmc:purchase-board:view`（否则 403），
没有任何业务查询或外发。

响应 `data`：

```json
{
  "total": 1,
  "matches": 1,
  "unknowns": 0,
  "no_matches": 0,
  "delivery_count": 0,
  "results": [
    {
      "object_key": "SYNTHETIC-1",
      "result": "match",
      "reason": null,
      "trace": [{"logic": "and", "result": "match", "conditions": []}],
      "branches": [],
      "rendered": {"group": "【metric_alert】合成模拟", "personal": "【metric_alert】合成模拟"}
    }
  ]
}
```

- `result` 仅 `match|no_match|unknown`。`delivery_count` 固定为 `0`。`rendered.group`、
  `rendered.personal` 由模板渲染得到（未登记字段输出「—」，不会泄漏未登记 facts）。
- `results[].reason` 为 null 或下列值：`MISSING_HARD_FACT`、`INVALID_HARD_FACT`、
  `HARD_ADMISSION_FAILED`、`MISSING_FACT`、`MISSING_SCOPE_FACT`、`SCOPE_MISMATCH`。
- 硬准入：`stage_code` 属于 S2/S3/S4、`overdue_days > 0`、`store_attributed === true`。
  缺失或非法类型（含把 `overdue_days` 传成字符串/布尔）→ `unknown`，绝不能当 0/false 命中；
  已知负值（S0/S9/UNKNOWN、未归属、逾期 ≤0）→ `no_match`。`wfs_not_ready` 只在被条件引用时必需。
  先做 scope（缺字段→`MISSING_SCOPE_FACT` unknown；不匹配→`SCOPE_MISMATCH` no_match），再做硬准入，最后评估自定义条件。
- 旧规则模拟保持原返回形状：无 `delivery_count`，`results[]` 无 `reason`/`rendered`。
- `trace` 条件组与逐条件追踪沿用原数组结构；`branches` 是命中的分支 label。`total` 最多 300。

## 6. 错误码

| HTTP | error.code | 场景 |
|---|---|---|
| 422 | NOTIFICATION_METRIC_NOT_APPROVED | 规则引用未批准或不存在的 metric |
| 422 | NOTIFICATION_METRIC_PAGE_MISMATCH | `page_key` 与指标不匹配 |
| 422 | NOTIFICATION_METRIC_EVENT_MISMATCH | `event_key` 与指标注册不符 |
| 422 | NOTIFICATION_METRIC_FIELD_UNREGISTERED | 条件/恢复/分支字段或 `scope` 键未登记 |
| 422 | NOTIFICATION_METRIC_OPERATOR_UNSUPPORTED | 运算符不支持，或 number/bool/enum 的取值类型/枚举不合法 |
| 409 | NOTIFICATION_METRICS_DISABLED | metric 规则提交 `enabled=true`（写前拒绝） |
| 409 | NOTIFICATION_STORAGE_UNAVAILABLE | 0124 未迁移，隔离表/维护表不存在 |
| 409 | NOTIFICATION_RULE_MAINTENANCE | 持久维护门禁开启，暂停新草稿写入/版本恢复 |
| 409 | NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID | `ops_notification_rule_maintenance` 控制记录缺失或非法 → fail closed（t12 F-02；`set_maintenance` 不重建） |
| 404 | RULE_NOT_FOUND / RULE_VERSION_NOT_FOUND | 规则或历史版本不存在（既有） |
| 403 | (FORBIDDEN/权限失败) | 缺目录权限、缺源页面权限 |
| 500 | RULE_STORAGE_CORRUPT | 旧读取器不支持新的 `metric_alert` 行时（隔离正是回滚前置条件） |

所有错误沿用统一 envelope：`{success:false,error:{code,message,...},meta,request_id}`（具体 message 由既有 API 层生成）。
`meta=null`；`request_id` 由现有中间件写入。

### 6.1 隔离维护 CLI 错误码（非 HTTP，t12）

`backend/scripts/notification_rule_quarantine.py` 的固定 stdout 错误码（不输出密码/完整 URL）：
`NOTIFICATION_RULE_QUARANTINE_TARGET_INVALID` / `..._TARGET_DRIVER_INVALID` / `..._TARGET_USERNAME_INVALID` /
`..._TARGET_DATABASE_INVALID` / `..._TARGET_HOST_INVALID` / `..._TARGET_PORT_INVALID` / `..._TARGET_SCHEMA_INVALID`
（t12 F-03 CLI 目标校验，exit 2）；冲突解除：`NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE`、
`NOTIFICATION_RULE_QUARANTINE_CONFIRM_RESTORE_ORIGINAL_REQUIRED`、`NOTIFICATION_RULE_QUARANTINE_RESOLUTION_INVALID`、
`NOTIFICATION_RULE_QUARANTINE_RECORD_NOT_CONFLICT`、`NOTIFICATION_RULE_QUARANTINE_RECORD_NOT_FOUND`、
`NOTIFICATION_RULE_QUARANTINE_CONFLICT_ALREADY_RESOLVED`、`NOTIFICATION_RULE_QUARANTINE_UNRESOLVED_RECORDS`（t12 F-04）。
T14 新增：`NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`（F-10：`resolve-conflict --resolution keep-existing` 在锁内重查后现有模板行不存在，拒绝且不改变 record/证据；exit 1）、
`NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`（F-11：restore / resolve-conflict 在 `maintenance_on=false` 时拒绝；exit 1）。
0124 downgrade 拒绝码：`NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT`、`NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`、
`NOTIFICATION_RULE_MAINTENANCE_ACTIVE`（t12 F-08；拒绝时 version 保持 0124）。

## 7. 示例（目录响应片段）

```json
{
  "success": true,
  "data": [{
    "page_key": "pmc_purchase_board",
    "page_label": "采购看板",
    "page_permission_key": "page:pmc:purchase-board:view",
    "metric_key": "pmc_purchase_board.overdue_purchase_order",
    "event_key": "metric_alert",
    "label": "采购看板采购单行逾期天数（待下单/待到货）",
    "unit": "day",
    "aggregation": "row",
    "business_timezone": "UTC",
    "business_date_field": null,
    "freshness_field": "calculated_at",
    "freshness_max_minutes": null,
    "trigger_cadence": "after_refresh",
    "condition_fields": [
      {"key": "overdue_days", "label": "逾期天数", "kind": "number", "operators": ["gt", "gte", "lt", "lte", "eq", "ne", "between"], "unit": "day", "enum_values": null, "default_op": "gt", "default_value": 0},
      {"key": "stage_code", "label": "采购单阶段", "kind": "enum", "operators": ["eq", "in", "not_in"], "unit": null, "enum_values": ["S2","S3","S4","S9","S0","UNKNOWN"], "default_op": "in", "default_value": ["S2","S3","S4"]},
      {"key": "wfs_not_ready", "label": "WFS 未就绪", "kind": "bool", "operators": ["eq"], "unit": null, "enum_values": null, "default_op": null, "default_value": null}
    ],
    "scope_fields": {"store": "store_id", "sku": "sku", "owner": "owner_uid", "item_id": "item_id"},
    "status": "READY_FOR_PRP",
    "decision_ref": "docs/data-sources/decisions/notification-metrics-catalog-decision.md",
    "authority_table": "dws_purchase_board"
  }],
  "error": null,
  "meta": null,
  "request_id": "..."
}
```

## 8. 只读性、数据来源与审计

| 接口 | 只读 | 写审计 / 数据来源 |
|---|---|---|
| GET /pages、GET /metrics | 是 | 代码内注册表；无 DB 查询、无写 |
| GET /fields | 是 | 旧 FIELDS 常量 |
| POST /simulate | 是 | 请求样本的内存评估；只读、无投递、无审计、无业务查询 |
| GET 草稿/versions | 是 | 读 `biz_notification_templates` 的 nr2_ 行 |
| POST/PUT/restore | 否（草稿） | 写 `biz_notification_templates` 与原版本 history；P1 无独立 audit 表；不得当作生产审计 |
| 隔离 CLI（非 HTTP） | 否 | 写 `ops_notification_rule_quarantine`（original_row/actor/reason/rule_version/conflict_detail）及 `ops_notification_rule_maintenance`；不写 P2 audit |

无外发：本期没有投递表、worker、事件生产者或激活接口。所有模拟响应 `delivery_count=0`；
所有验收的投递数必须=0。无生产数据库/外部 API/old-system 访问。

## 9. 验证覆盖与边界

相关测试：`backend/tests/modules/notification_rules/test_metric_registry.py`、
`test_metric_catalog_router.py`、`test_metric_engine.py`、`test_metric_rule_api_postgresql.py`、
`test_notification_quarantine_postgresql.py`、`test_notification_rule_quarantine_cli.py`、
`test_v2_compat_fixture.py`；前端 `NotificationRulesPanel.test.tsx`、`notificationRulesApi.test.ts`、
`notificationMetricsApiDocs.test.ts`、`e2e/notification-metrics-catalog.spec.ts`。

迁移/环境限制（不得改写）：隔离 PG 只放行 `notification_p1_test`，测试用同库随机 schema + search_path；
全链 `alembic upgrade` 到 0124 被基线 0036 的 `public.*` 硬编码阻塞，实际验证为
`alembic stamp 20261215_0122_woo_site_coverage` → `upgrade 0124` → `downgrade 0122` → `upgrade 0124`。
V2 0123 不在本提交基线中，只是专门合成夹具；不得声称原 0123 实现已运行。

## 10. 历史：t12 第二轮修复（F-01～F-08）对 API / CLI 契约的补充（已被 §11 覆盖，保留记录）

- **F-01 隔离恢复**：`restore` 先校验 record/original 的 original_id、event_key、规则类型、metric_key 及文档有效性；类型/身份/指标不一致或损坏文档 → `conflict`（`conflict_detail` 记 reason + evidence），不写 biz 表、不改 `original_row`；只有同身份同指标合法低版本 → `replaced`。
- **F-02 维护门禁 fail-closed**：控制记录缺失或异常 → 409 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（`storage_ready` 缺失仍 `NOTIFICATION_STORAGE_UNAVAILABLE`）；`set_maintenance` 只 UPDATE，不 upsert 重建；`quarantine_status` 曝 `maintenance_state_valid`。
- **F-04 冲突解除**：CLI `resolve-conflict --resolution keep-existing | restore-original [--record-id <id>] [--confirm-restore-original] --actor <操作者> --reason <理由> --confirm-isolated`；新 restore_status `conflict_kept_existing` / `conflict_restored_original`；`restore-original` 必须显式 `--confirm-restore-original` 且仅限同 identity/同 metric/合法文档冲突，非法 → `NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE`；幂等；全部解决（unresolved=0）后 `end-maintenance` 成功、草稿写入恢复。
- **F-03 CLI 目标校验**：CLI 在写操作前校验 `get_settings().sqlalchemy_url()`：driver `postgresql+psycopg`、database/username `notification_p1_test`、host ∈ {127.0.0.1, localhost, ::1, 172.21.192.1}、port 55432、query 只允许 `options=-csearch_path=nrq_*`；错误目标 exit 2 + 固定 stdout 错误码，不打印密码/完整 URL。
- **F-08 0124 downgrade 锁**：downgrade 先 `SELECT pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))`（与写入同一事务锁）再重查隔离记录/控制记录/维护状态；`NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT` / `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID` / `NOTIFICATION_RULE_MAINTENANCE_ACTIVE`；拒绝时 version 保持 0124。
- 复验：t3 verifier 106 passed / 19 finding 回归 / 12 probe / 25 CHECK_PASS；t4/t5 reviewer verdict=pass。详见 `T12-CODEX-FINDINGS-FIX-REPORT.md`、`T13-FINAL-ACCEPTANCE-REPORT.md`。

## 11. T14 修复（F-09～F-11）对 API / CLI 契约的补充

- **F-09（Blocker）身份契约**：新建 metric 草稿 `router.py:198-201,238` INSERT 使用同一个 `new_id`：**DB 行 `id` == 公开 rule id（API `id`）== `event_key` 的 `nr2_` 后缀**。`quarantine.py:344-382` `_snapshot_identity_conflict` 只独立比较 `record.original_id ↔ original_row.id` 与 `record.event_key ↔ original_row.event_key`（+ `rule_version`），删除 derived event_key 推导与 `RULE_EVENT_KEY_PREFIX`。**历史双 UUID 合法记录（db id ≠ 后缀）仍可 quarantine→restore 且原 id/event_key 保留**；真身份冲突（篡改 `original_row.id` 或 `event_key`）仍判 `QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH`，evidence 含 `original_id`/`event_key`，无 `event_key_from_original_id`，不恢复模板。真实 API 两轮连续隔离恢复：restored=1、conflicts=0、逐字段一致（`t14-verifier-api-roundtrip.log` 89 CHECK_PASS；`T15-FINAL-ACCEPTANCE-REPORT.md` §4）。
- **F-10（High）keep-existing 缺失目标**：`quarantine.py:623-637` `_lock_existing_template`（advisory lock 事务内 `SELECT ... FOR UPDATE` 重查）；`:707-733` 全量预校验，`keep-existing` 且 `existing is None` → `NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`；record 仍 `conflict`、`conflict_detail` 证据保留、unresolved 不变、`end-maintenance` 仍被阻断。`:735-790` 全部预校验通过才写（批量原子、无半成功）。`restore-original` 校验 + `confirm_restore_original` 二次确认保留。
- **F-11（Medium）维护状态校验**：`quarantine.py:157-166` `_require_maintenance_active`；`restore`（`:515-522`）与 `resolve-conflict`（`:640-667`）在 `acquire_write_lock` + `storage_ready` 之后重读控制记录：有效但 `maintenance_on=false` → `NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`；缺失/非 bool → `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（fail-closed，不重建）。`set_maintenance` 重读控制行且 `unresolved>0` 阻断关闭；`begin-maintenance` 合法 `false→true` 仍可；CLI 捕获后固定 stdout 错误码 + exit 1。
- 复验（T14）：t2 verifier 全量 120 passed（改前 106 + 新增 14，0 failed / 0 skipped）、14 新回归 14 passed、19 finding 回归 19 passed、3 t7 F-01 passed、ruff 4 项 exit 0、独立 probe 12 PASS、roundtrip 89 CHECK_PASS、matrix 71 CHECK_PASS、前端 Vitest 21 / tsc / lint / build / Playwright 6（mocked）、`git diff --check` exit 0、47 项范围不变；t3 reviewer 独立复跑 120 passed / 14 passed / ruff 0 / 自写探针 74 CHECK_PASS，verdict=pass（findings=[]）。详见 `T14-CODEX-FINDINGS-FIX-REPORT.md`、`T15-FINAL-ACCEPTANCE-REPORT.md`。
