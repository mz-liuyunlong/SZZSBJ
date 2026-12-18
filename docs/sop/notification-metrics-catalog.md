# 通知规则 · 采购逾期指标草稿 SOP（P1）

- 版本：P1 v3（T14 轮），2026-12-18
- 页面入口：设置 → 业务配置 → 通知规则
- 页面右上角帮助：`/help/notification-metrics-catalog.html`（由 `frontend/public/help/notification-metrics-catalog.html` 提供，新标签打开；`BusinessConfigPage` 通知 tab 的 PageShell `headerActions` 链接）。
- 相关：`docs/api/notification-metrics-catalog.md`、`docs/data-sources/decisions/notification-metrics-catalog-decision.md`、`PRPs/notification-metrics-catalog.md`

## 功能位置

现有「设置 → 业务配置 → 通知规则」页面，不新增导航、不新增第二套后台。页面在旧通知规则编辑器上增加「业务页面 → 预警指标」的目录选择和合成模拟。

## 这个页面是干嘛的 / 谁需要使用

供有权限的通知规则配置管理员（现有写权限为超级管理员；目录读取要求费用规则页查看 + 采购看板查看）为唯一获批的采购逾期指标配置条件、保存草稿、恢复历史版本并做纯合成模拟。

**P1 只保存草稿与离线合成模拟：不启用规则、不读取业务库、不发送飞书/私聊，投递数恒为 0。** 这不是自动预警上线。

## 操作步骤

1. 打开通知规则，点「新增规则」或编辑已有草稿。
2. 先选「业务页面」→「预警指标」。当前只应有「采购看板 → 采购逾期」可见；加载失败时页面显示错误和重试，不显示本地回退列表。无目录时显示空态（下拉禁用）。
3. 选择指标后，页面用目录的 `condition_fields` 生成条件编辑器：`overdue_days`（数值，单位天）、`stage_code`（枚举 S2/S3/S4/S9/S0/UNKNOWN）、`wfs_not_ready`（布尔）；运算符和默认值也来自目录。`overdue_days` 默认 `gt 0`，`stage_code` 默认 `in [S2,S3,S4]`。
4. 切换页面或指标会确认并重置：触发条件、恢复条件、分支、通知对象与发送策略。新指标草稿的收件人保持为空，**不会调用真实通知对象目录（/targets）**。
5. 保存只保存草稿（`enabled=false`），然后从接口回读确认。页面不提供启用按钮。
6. 「模拟验证」只使用你输入的合成样本。固定填入 `stage_code`、`overdue_days`、`store_attributed` 三项硬准入事实（前两项沿用目录的字段 label/枚举/数值控件）；如规则引用 `wfs_not_ready` 再填该项。facts 原样提交。
7. 查看结果：`match`（命中）、`no_match`（未命中）、`unknown`（无法判断），并看 `trace` 逐条条件、`branches` 命中分支、`rendered.group/personal` 预览与 `reason`。`delivery_count` 恒为 0，模拟从不发送。
8. 查看历史版本可通过版本入口；有写权限的用户恢复旧版本会生成新的草稿版本（`enabled=false`），仍需重新校验。

## 字段说明（目录与模拟）

- 指标：`pmc_purchase_board.overdue_purchase_order`，`event_key=metric_alert`，单位 `day`，聚合 `row`。
- 硬准入（服务端固定，规则只能在此基础上缩小）：`stage_code ∈ {S2,S3,S4}` 且 `store_attributed=true` 且 `overdue_days > 0`。`store_attributed` 不是条件字段。
- 时间：`business_timezone=UTC`、`business_date_field=null`，是 DWS 刷新时 UTC 日期快照，不按读取日重算。
- 新鲜度：`freshness_field=calculated_at`；`freshness_max_minutes=null`（1560 分钟只是候选、未批准，不写生效值）。
- `scope_fields={store:"store_id", sku:"sku", owner:"owner_uid", item_id:"item_id"}`；规则 `scope` 用映射后的 `store_id/sku/owner_uid/item_id` 作为键，只能缩小，不能指定表名或来源账号。
- `state_key_fields` 与 `object_key_fields` 见目录响应；`trigger_cadence=after_refresh` 仅是元数据，P1 不启动事件。
- 模拟 `reason`：`MISSING_HARD_FACT`/`INVALID_HARD_FACT` → 硬准入事实缺失或类型不合法，`unknown`；
  `HARD_ADMISSION_FAILED` → 已知不满足硬准入（S0/S9/UNKNOWN、未归属、逾期 ≤0），`no_match`；
  `MISSING_FACT` → 规则引用的事实缺失，`unknown`；`MISSING_SCOPE_FACT`→范围事实缺失，`unknown`；
  `SCOPE_MISMATCH`→不在范围，`no_match`；`reason=null` 表示无异常（match 或已按条件得到结果）。
- **缺失/非法类型永远是 unknown，不当作 0/false，也不会 match**；只对已明确不符合硬准入的值返回 no_match。

## 数据来源

- 目录字段来自代码内只读注册表 `backend/app/modules/notification_rules/metric_registry.py`（NEW_SYSTEM_OWNED，随代码评审发布）。
- 草稿来自 `biz_notification_templates` 的 `nr2_` 文档（原有存储）；P1 没有新的业务表与事件生产者。
- `dws_purchase_board` 只作为字段/血缘依据，P1 的目录/模拟不读其业务行；`calculated_at` 由既有采购 DWS 刷新写。
- 迁移 0124 只新增 `ops_notification_rule_quarantine`（隔离记录）与 `ops_notification_rule_maintenance`（持久维护门禁）。
- 目录与模拟不读取真实收件人目录、不连接外部 API、不写投递表。

## 权限说明

- 目录 `GET .../pages`、`GET .../metrics`：`page:settings:fee-rules:view`；逐指标还要求 `page:pmc:purchase-board:view`。缺目录权限 403；只有目录权限返回空目录；两层齐才见唯一指标；超管通配授权沿用现有实现。
- 新规则保存/更新/恢复/模拟：沿用现有通知规则管理门禁并在服务端复核源页权限。新指标 `enabled=true` 写前 409 `NOTIFICATION_METRICS_DISABLED`。
- API 文档页面（数据中心 → API文档 →「通知指标目录」）由 `data_center.api_docs.view` 控制，不是普通业务用户入口，也不等于业务接口权限。
- 目录、模拟无写审计；写草稿沿用原 `biz_notification_templates`。P1 不提供独立合规审计表（P2 另批）。

## 常见问题

- 看不到业务页面/指标：先确认有对应两层权限；无已批准可配指标时显示空态，不要使用未批准指标。
- 保存报 422 `NOTIFICATION_METRIC_*`：检查页面/指标/事件三键与目录一致、字段和运算符来自目录、枚举/数值合法、`scope` 只用 `store_id/sku/owner_uid/item_id`。
- 保存/恢复报 409 `NOTIFICATION_RULE_MAINTENANCE`：回滚维护门禁开启，应停止写入；不要绕过。
- 报 409 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`：维护控制记录缺失或非法，系统 fail-closed；不要尝试重建/绕过，联系管理员。
- 报 `NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`（T14 F-11，CLI restore / resolve-conflict）：维护门禁未开启（`maintenance_on=false`），维护类写操作被拒绝；请先 `begin-maintenance` 再执行 restore / resolve-conflict，不要绕过。
- 报 `NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`（T14 F-10，CLI resolve-conflict `--resolution keep-existing`）：现有模板行已不存在，不能“保留现有”；记录仍为 `conflict`、unresolved 不变，需按实际数据决定 `restore-original`（合法冲突并带 `--confirm-restore-original`）或保留记录继续排查，不要假定已解决。
- 报 409 `NOTIFICATION_STORAGE_UNAVAILABLE`：隔离迁移 0124 未就绪，联系管理员，不能回退到本地假数据。
- 模拟显示 unknown：按 `reason` 检查缺少哪项硬准入/事实或类型是否合法；不要把它当 no_match。
- 没有启用按钮：P1 设计如此；不要直接调用 API 设 `enabled=true`（会被 409 拒绝）。

## 注意事项

- 1560 分钟是候选、未批准；不写进注册表/接口为生效值，也不作为 P1 自动发送承诺。真实刷新/覆盖延迟、历史 as_of 补扫识别留 P2。
- 其他 11 个指标、启用/事件/补扫/真实收件人与投递、生产迁移均属于后续交付，不得在本切片运行。
- 不得修改 `.env`、old-system、生产地址；只允许隔离合成 PostgreSQL 的测试。
- 迁移基线与验证限制：全链到 0124 被基线 0036 `public.*` 硬编码阻塞；使用
  `alembic stamp 20261215_0122_woo_site_coverage` → `upgrade 0124` → `downgrade 0122` → `upgrade 0124`。
  隔离 PG 只放行 `notification_p1_test`，用同库随机 schema+search_path。V2 0123 不在基线，只用专门合成夹具，不能声称原 0123 已运行。

## 隔离、恢复与回滚（高危，仅维护人员在隔离合成库执行）

维护命令：`backend/scripts/notification_rule_quarantine.py`。必须同时具备 `APP_ENV=test`、
`NOTIFICATION_RULE_QUARANTINE_ISOLATED=true` 与 `--confirm-isolated`，并且 `--actor`、`--reason` 非空；
命令在隔离库的同一事务取 PostgreSQL advisory lock（与保存/更新/恢复共用），自动写入持久维护门禁
`ops_notification_rule_maintenance.control_key='notification_rule_write'`。

```powershell
# 只在已获准的隔离合成库；不要对生产或共享库运行
cd backend
$env:APP_ENV = 'test'
$env:NOTIFICATION_RULE_QUARANTINE_ISOLATED = 'true'
$env:TEST_DATABASE_URL = '<隔离合成库 URL>'

uv run python scripts/notification_rule_quarantine.py status
uv run python scripts/notification_rule_quarantine.py begin-maintenance --actor "<操作者>" --reason "<理由>" --confirm-isolated
uv run python scripts/notification_rule_quarantine.py quarantine --actor "<操作者>" --reason "<理由>" --confirm-isolated
uv run python scripts/notification_rule_quarantine.py restore --actor "<操作者>" --reason "<理由>" --confirm-isolated
uv run python scripts/notification_rule_quarantine.py end-maintenance --actor "<操作者>" --reason "<理由>" --confirm-isolated
```

标准回滚步骤（回滚前先停新草稿写入，门禁持续覆盖整个回滚窗口）：

1. `begin-maintenance` 置持久门禁；期间新 metric 草稿保存/更新/恢复返回 409 `NOTIFICATION_RULE_MAINTENANCE`，旧规则不受影响。
2. `quarantine` 在同一事务：锁定 `biz_notification_templates` 中 `left(event_key,4)='nr2_'` 且 spec 的 `metric_key` 非空、`event_key='metric_alert'` 的行；复制完整 `original_row`（id/event_key/title/body_template/enabled/updated_by/updated_at/version）到 `ops_notification_rule_quarantine`，记录 actor/reason/rule_version/quarantined_at；同事务从 `biz_notification_templates` 删除。任一步失败整事务回滚；重复执行幂等。
3. 隔离后旧 `/rules` 读取器不报 `RULE_STORAGE_CORRUPT`（metric 行已不在模板表）；legacy `/templates/list` 不列被隔离规则；legacy `/notifications/queue` 的 `event_key=metric_alert` 返回 422 `EVENT_NOT_ALLOWED`。
4. `restore` 只处理 `quarantined` 原记录：无冲突→ `restored`；已有版本更低→ `replaced`（记录差异）；已有版本更高→ `conflict`（保留高版）；同版本内容相同→ `already_present`；同版本内容不同→ `conflict`（绝不静默覆盖）。只有同一身份、同一指标、合法文档的低版本才可 `replaced`；跨类型、不同 original_id、损坏文档、metric_key 不一致一律 `conflict`（`conflict_detail` 记 reason+evidence，原隔离记录与现有行都不能被破坏）。`quarantine` 记录保留 original_id/event_key/rule_version/original_row/actor/reason/quarantined_at/restore_status/restored_at/restored_by/conflict_detail。
   `conflict` 不能静默覆盖：用 `resolve-conflict --resolution keep-existing` 明确保留现有版本；仅同 original_id、同 metric、文档有效的合法冲突可在 `--confirm-restore-original` 后 `--resolution restore-original` 恢复原版本；身份/类型/指标不一致绝不允许强制覆盖（`NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE`）。解除后 restore_status 变为 `conflict_kept_existing` / `conflict_restored_original`。
   **身份约定（T14 F-09）**：新建 metric 草稿的数据库行 id = 公开 rule id（API `id`）= `event_key` 的 `nr2_` 后缀；快照身份校验独立比较 `record.original_id ↔ original_row.id` 与 `record.event_key ↔ original_row.event_key`（+ `rule_version`），不再从 `original_id` 推导 event_key。因此修复前产生的“DB id ≠ 后缀”历史双 UUID 记录仍可正常恢复（原 id/event_key 保留）；只有对应字段真正不一致时才判 `QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH`。
   **F-10**：`resolve-conflict --resolution keep-existing` 会在锁内 `SELECT ... FOR UPDATE` 重查现有模板行；若已不存在（`existing is None`）→ 拒绝 `NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`，record 仍 `conflict`、证据保留、unresolved 不变，不会假解决；批量先全量预校验再写（任一不可处理 → 整批回滚、无半成功）。
5. 只要 `quarantined` 或 `conflict` 存在，`end-maintenance` 拒绝（`NOTIFICATION_RULE_QUARANTINE_UNRESOLVED_RECORDS`），不能提前解除停写。`status` 可查 storage_ready/maintenance_on/by_status/unresolved。
   **F-11 维护状态校验**：`restore` 与 `resolve-conflict` 在取共享 advisory lock 后重读 `ops_notification_rule_maintenance` 控制记录：`maintenance_on=false` → 拒绝 `NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`（record 保持 quarantined/conflict、不写模板）；控制记录缺失/非法 → `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（fail-closed，不重建）。`begin-maintenance` 合法 `false→true` 仍可；`set_maintenance` 重读控制行且 unresolved>0 时不能关闭；CLI 捕获后固定错误码 + exit 1。
6. 迁移 `downgrade` 在存在任何隔离记录（包括已恢复）、`maintenance_on=true` 或维护控制记录缺失时失败关闭：`NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT` / `NOTIFICATION_RULE_MAINTENANCE_ACTIVE` / `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`；downgrade 先取 `pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))`（与写入同一事务锁）再重查（t12 F-08）。不能强删审计记录；保留隔离表并继续用同一份回滚证据。

### 冲突解除 CLI（t12 F-04）

```powershell
uv run python scripts/notification_rule_quarantine.py resolve-conflict --resolution keep-existing --actor "<操作者>" --reason "<理由>" --confirm-isolated
uv run python scripts/notification_rule_quarantine.py resolve-conflict --resolution restore-original --confirm-restore-original --record-id "<record id>" --actor "<操作者>" --reason "<理由>" --confirm-isolated
```

- `--resolution keep-existing`：接受现有模板行（保留现有内容），不改写；若锁内重查发现现有模板行不存在 → 拒绝 `NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`（T14 F-10），record 仍 `conflict`、unresolved 不变；`--resolution restore-original`：必须带 `--confirm-restore-original`，且仅同 original_id、同 metric、文档有效的合法冲突可恢复原版，身份/类型/指标不一致绝不可强制覆盖；非法 → `NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE`。
- `--record-id` 可选（默认处理全部 conflict 记录）；幂等（已解决 → `already_resolved`）；原 conflict_detail 的 reason/evidence 保留，追加 resolution/actor/reason/time/version/evidence。
- 未解决 conflict 仍阻止 `end-maintenance`（`NOTIFICATION_RULE_QUARANTINE_UNRESOLVED_RECORDS`）；全部解决（unresolved=0）后 `end-maintenance` 成功、草稿写入恢复。

### t12 维护门禁与 CLI 目标校验

- **F-02 fail-closed**：`ops_notification_rule_maintenance` 控制记录缺失或 `maintenance_on` 非 bool → 409 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（`storage_ready` 缺失仍 `NOTIFICATION_STORAGE_UNAVAILABLE`）；`set_maintenance` 只 UPDATE，不再 upsert 重建缺失记录；`quarantine_status` 曝 `maintenance_state_valid`。不要试图绕过，联系管理员恢复控制记录。
- **F-03 CLI 目标校验**：`notification_rule_quarantine.py` 在写操作前解析 `get_settings().sqlalchemy_url()` 并校验：driver `postgresql+psycopg`、database/username `notification_p1_test`、host ∈ {127.0.0.1, localhost, ::1, 172.21.192.1}、port 55432、query 只允许 `options=-csearch_path=nrq_*`；错误目标 exit 2 + 固定 stdout 错误码（`NOTIFICATION_RULE_QUARANTINE_TARGET_*`），不打印密码或完整 URL；生产代码不 import tests。

## 相关页面

- 通知规则页：设置 → 业务配置 → 通知规则
- 数据中心 → API文档 →「通知指标目录」：`docs/api/notification-metrics-catalog.md`
- 数据源决策：`docs/data-sources/decisions/notification-metrics-catalog-decision.md`
- 实施与审查：`PRPs/notification-metrics-catalog.md`、`docs/delivery/notification-metrics-catalog-handoff.md`

## 版本记录

- 2026-12-18 P1 v1：按本次用户直接指令记录授权，补 P1 唯一采购逾期指标目录、草稿/恢复/合成模拟、现有页面和 0124 隔离迁移 SOP。无 P2 生产外发。
- 2026-12-18 P1 v2（t12 第二轮）：Codex needs_revision F-01～F-08 修复后同步 —— 新增 `resolve-conflict`（keep-existing / restore-original / `--confirm-restore-original`）与 `conflict_kept_existing` / `conflict_restored_original` 状态；新增 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID` fail-closed；CLI 实际数据库目标校验；0124 downgrade 取共享 advisory lock 后重查。
- 2026-12-18 P1 v3（T14 轮）：Codex 新发现 F-09（Blocker）/ F-10（High）/ F-11（Medium）修复后同步 —— 身份约定：新建草稿 DB 行 id = 公开 rule id = `event_key` 后缀，历史双 UUID 合法记录仍可恢复，快照身份独立比较不再推导；`keep-existing` 缺目标 → `NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`；维护类写操作锁后重读维护状态，`maintenance_on=false` → `NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`（缺控制行仍 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`）；`begin-maintenance` false→true 合法；unresolved>0 阻断 end-maintenance。
