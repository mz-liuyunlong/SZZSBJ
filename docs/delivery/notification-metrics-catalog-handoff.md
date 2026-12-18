# 通知指标目录 P1 最终本地交接（CODEX_HANDOFF）

- 日期：2026-12-18
- 阶段：**T14 最终集成完成。Codex 复审 T13 后新发现 F-09（Blocker）/ F-10（High）/ F-11（Medium）→ t1 修复 → t2 verifier 独立联合验收 → t3 reviewer 独立复审 verdict=pass（findings=[]）→ F-09～F-11 全部 CLOSED。最终结论 pass。** 上一轮 t12 的 F-01～F-08 仍 CLOSED（历史，见下文 t12 历史章节）。
- 交付状态：**本地交付；未提交、未创建 PR、未合并、未部署；由负责人执行 Git 发布。** 不得称 `ready`/`implemented`/上线。
- Task：`notification-metrics-p1`；主执行角色：架构师（统筹 backend/frontend/verifier/reviewer）；模块：notification_rules。
- Worktree/branch/base：P1 专用独立工作树（绝对路径见 `PRPs/notification-metrics-catalog.md` 顶部），`codex/notification-metrics-p1`，`f04cf538fe59ee2283a718ce36c8ae7c6fabf3b5`；最终 `git status` = 47 项（15 tracked modified + 32 untracked），无 staged，HEAD 仍为 base（未 commit）。

## 最终结论

- 验收：**CAP-01～04 = 4/4 PASS，P1-01～14 = 14/14 PASS**（T14 轮 t2 verifier 全量复跑 120 passed 无回归；逐项见 `docs/delivery/notification-metrics-catalog-acceptance-matrix.md` §0-§2）。
- 复审：T14 轮 Codex 新发现的 **F-09 / F-10 / F-11 全部 CLOSED**（t3 reviewer verdict=pass，findings=[]，无回归）。逐项见 `D:/projects/SZZSBJ-notification-p1-tools/T14-CODEX-FINDINGS-FIX-REPORT.md`、`T14-REVIEW-REPORT.md`、`T15-FINAL-ACCEPTANCE-REPORT.md`。
- 历史（t12 轮）：F-01～F-08 全部 CLOSED（t4 后端 / t5 前端 verdict=pass）。逐项见 `T12-CODEX-FINDINGS-FIX-REPORT.md`、`T12-REVIEW-REPORT.md`、`T13-FINAL-ACCEPTANCE-REPORT.md`。
- 历史：t7 首轮的 F-01 blocker（维护停写门禁可被 legacy payload 绕过）曾由 t9 修复、t11 复跑 89 passed、t10 复审 verdict=pass 关闭；与 t12 轮的 F-01（隔离恢复跨类型/跨身份覆盖）编号不同，不可混同。
- 授权：2026-12-18 用户本次直接指令（见数据源决策）；本地实施与隔离验证，不是生产授权。1560 分钟仍是候选、`freshness_max_minutes=null`；真实刷新/覆盖延迟、历史 as_of 补扫识别留 P2。
- 全程投递 0。未连接生产、未调真实外部 API、未修改 `.env`/锁文件/CI/old-system。

## 本轮（T14）修复摘要 — 全部在 47 项 P1 工作树内

- **F-09（Blocker）实际 API 创建草稿隔离后无法恢复**：根因是新建草稿 DB 行 `id` 用第二个 `uuid4()`（与公开 rule id = `event_key` 的 `nr2_` 后缀不同），且隔离快照身份校验从 `original_id` 推导 event_key。修复：`router.py:198-201,238` 新建草稿 INSERT `"id": new_id`（**DB 行 id == 公开 rule id == event_key 后缀**，一个 UUID）；`quarantine.py:344-382` `_snapshot_identity_conflict` 只独立比较 `record.original_id ↔ original_row.id` 与 `record.event_key ↔ original_row.event_key`（+ `rule_version`），删除 derived event_key 推导与 `RULE_EVENT_KEY_PREFIX`。**历史双 UUID 合法记录（db id ≠ 后缀）仍可恢复且原 id/event_key 保留**；真身份冲突仍判 `QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH`。
- **F-10（High）keep-existing 缺失目标假解决**：`quarantine.py:623-637` `_lock_existing_template`（advisory lock 事务内 `SELECT ... FOR UPDATE` 重查）；`:707-733` 全量预校验，`keep-existing` 且 `existing is None` → **新错误码 `NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`**（record 仍 conflict、证据保留、unresolved 不变、不能 end-maintenance）；`:735-790` 全部通过才写（批量原子、无半成功）。`restore-original` 校验 + `confirm_restore_original` 保留。
- **F-11（Medium）维护状态校验**：`quarantine.py:157-166` `_require_maintenance_active`；`restore`（`:515-522`）与 `resolve-conflict`（`:640-667`）在 lock + `storage_ready` 之后重读控制记录：有效但 `maintenance_on=false` → **新错误码 `NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`**；缺失/非法 → `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（fail-closed，不重建）。`set_maintenance` 重读控制行，`unresolved>0` 阻断 `end-maintenance`（`..._UNRESOLVED_RECORDS`）；`begin-maintenance` 合法 `false→true` 仍可；CLI 捕获后 exit 1。
- 新增 14 条真实 PostgreSQL 回归（1 metric API 主验收 + 10 quarantine + 3 CLI）；全量 120 passed（改前 106 + 14）。

## 历史（t12）修复摘要 — 全部在 47 项 P1 工作树内

- **F-01（High）隔离恢复跨类型/跨身份覆盖**：`quarantine.py:298-322` `_document_metric_key`、`:325-362` `_snapshot_identity_conflict`、`:384-492` `_evaluate_restore`、`:495-567` `restore_quarantined_rules` 校验 original_id/event_key/规则类型/metric_key/文档有效性；不一致 → conflict，只有同身份同指标合法低版本才 replaced。
- **F-02（High）维护控制记录缺失 fail closed**：`quarantine.py:94-118` `_maintenance_state` → 缺记录或 `maintenance_on` 非 bool → 409 `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`；`set_maintenance` 只 UPDATE 不重建；`router.py:120-125` 同一门禁。
- **F-03（High）CLI 数据库目标校验**：`scripts/notification_rule_quarantine.py:27-63` `_target_error` + `:66-86` `_guard` 校验 driver/database/username/host/port/`options=-csearch_path=nrq_*`；错误目标 exit 2、固定错误码、不泄露密码/URL。
- **F-04（Medium）冲突解除闭环**：`quarantine.py:569-744` `resolve_quarantine_conflicts` + CLI `resolve-conflict --resolution keep-existing|restore-original [--record-id <id>] [--confirm-restore-original]`；新增 status `conflict_kept_existing`/`conflict_restored_original`（0124 CHECK 允许值含）；非法强制恢复 → `NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE`；全部解决后 `end-maintenance` 成功恢复写入。
- **F-08（Medium）0124 downgrade 加锁**：`0124:24` 硬编码 `ADVISORY_LOCK_KEY`，`:96-113` downgrade 先 `pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))` 再重查：`NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT` / `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID` / `NOTIFICATION_RULE_MAINTENANCE_ACTIVE`，拒绝时 version 保持 0124。
- **F-05/F-06/F-07（Medium，前端）**：`NotificationRulesPanel.tsx` 保存成功立即 `setEditingId(saved.id)` 并区分保存失败 vs 保存成功但列表刷新失败（`retrySaveReload` 只 GET；下次 PUT）；`notificationMetricModel.ts` `matchMetricCatalog` + 重试恢复 `metricCatalog` + 请求 token；`metricRule` 条件渲染（legacy 隐藏目录选择器、metric 隐藏业务事件 selector；复制/恢复走跨型 422 guard，`router.py:217-218`）。

## Implemented

- 后端：`backend/app/modules/notification_rules/metric_registry.py` 唯一 `pmc_purchase_board.overdue_purchase_order` 注册表（`READY_FOR_PRP` 一项）；`router.py` 的 `GET /pages`、`GET /metrics`（双层权限）、metric_alert RuleSpec 的保存/列表/版本/恢复/模拟扩展、F-01 修复与 T14 F-09 身份统一（新建草稿 DB id = 公开 rule id = event_key 后缀）；`engine.py` 三态硬准入模拟、安全 `rendered`、`delivery_count:0`、`reason`；`quarantine.py` 隔离/恢复/持久维护门禁 + t12 的 F-01/F-02/F-04 修复 + T14 的 F-09 独立身份比较 / F-10 全量预校验与锁内重查 / F-11 `_require_maintenance_active`；`backend/alembic/versions/20261218_0124_notification_quarantine.py`（含 F-08 downgrade 锁）；`backend/scripts/notification_rule_quarantine.py` CLI（status/begin-maintenance/end-maintenance/quarantine/restore/**resolve-conflict**，含 F-03 目标校验）。
- 前端：`frontend/src/api/notificationRulesApi.ts` 目录类型/客户端；`frontend/src/pages/settings/{NotificationRulesPanel.tsx,NotificationConditionEditor.tsx,NotificationMetricSimulation.tsx,notificationMetricModel.ts}` 目录选择/切换重置/草稿/模拟/错误重试/无启用入口 + t12 的 F-05/F-06/F-07 修复；`BusinessConfigPage.tsx` 通知 tab PageShell headerActions 链接 `/help/notification-metrics-catalog.html`；`frontend/public/help/notification-metrics-catalog.html`；`frontend/src/pages/data-center/{notificationMetricsApiDocs.ts,apiDocsMockData.ts}`；`frontend/e2e/notification-metrics-catalog.spec.ts`。
- 文档：`docs/api/notification-metrics-catalog.md`、`docs/sop/notification-metrics-catalog.md`、`docs/delivery/notification-metrics-catalog-acceptance-matrix.md`、本文件、`docs/data-registry/DATA_INTERFACE_REGISTRY.md`、`docs/data-sources/decisions/notification-metrics-catalog-decision.md`、`PRPs/notification-metrics-catalog.md`、`docs/tasks/TASK_REGISTRY.md`、API/SOP README、`CODEX_HANDOFF.md`。

## Files changed（P1 工作树相对路径）

- `backend/app/modules/notification_rules/{metric_registry.py,engine.py,router.py,quarantine.py}`
- `backend/alembic/versions/20261218_0124_notification_quarantine.py`、`backend/scripts/notification_rule_quarantine.py`
- `backend/tests/modules/notification_rules/{test_metric_registry.py,test_metric_catalog_router.py,test_metric_engine.py,test_metric_rule_api_postgresql.py,test_notification_quarantine_postgresql.py,test_notification_rule_quarantine_cli.py,test_v2_compat_fixture.py,_metric_test_support.py,_pg_support.py,_v2_compat_fixture.py}`、`backend/tests/db/test_alembic_scaffold.py`
- `frontend/src/api/notificationRulesApi.ts`（+`notificationRulesApi.test.ts`）
- `frontend/src/pages/settings/{NotificationRulesPanel.tsx,NotificationRulesPanel.css,NotificationRulesPanel.test.tsx,NotificationConditionEditor.tsx,NotificationMetricSimulation.tsx,notificationMetricModel.ts,BusinessConfigPage.tsx,BusinessConfigPage.test.tsx}`
- `frontend/src/pages/data-center/{notificationMetricsApiDocs.ts,notificationMetricsApiDocs.test.ts,apiDocsMockData.ts}`、`frontend/public/help/notification-metrics-catalog.html`、`frontend/e2e/notification-metrics-catalog.spec.ts`、`frontend/src/config/navigation.ts`
- `docs/api/{notification-metrics-catalog.md,README.md}`、`docs/sop/{notification-metrics-catalog.md,README.md}`、`docs/delivery/{notification-metrics-catalog-acceptance-matrix.md,notification-metrics-catalog-handoff.md}`、`docs/data-registry/DATA_INTERFACE_REGISTRY.md`、`docs/data-sources/decisions/notification-metrics-catalog-decision.md`、`PRPs/notification-metrics-catalog.md`、`docs/tasks/TASK_REGISTRY.md`、`CODEX_HANDOFF.md`
- `.planning/current/{task_plan.md,findings.md,progress.md}`（本地记录，不纳入 staging/commit/PR）

## Validation（T14 最终实测，详情见最终验收矩阵 §0.3 / T15 报告）

- **T14 最终实测（当前有效，详情见最终验收矩阵 §0.3 / `T15-FINAL-ACCEPTANCE-REPORT.md` §3）**：t2 verifier 独立联合验收（全部 exit 0，0 failed / 0 skipped）：全量 **120 passed in 180.92s**；13 scaffold passed；19 finding 回归 19 passed；原 t7 F-01 3 passed；T14 新回归 **14 passed in 50.72s**；ruff check/format 4 项 exit 0；frontend 定向 Vitest **2 files / 21 passed**；tsc 0 diagnostics；lint 0 errors / 6 既有 warnings；build 11233 modules；Playwright **6 passed**（mocked）；独立隔离 PG probe **12 PASS**；`t6_concurrency_check.py` 3 行 PASS；`t11_gate_probe_assert.py` 6 断言 PASS；**真实 FastAPI TestClient + 隔离 PG roundtrip 89 CHECK_PASS**（两轮连续隔离恢复，逐字段一致）；F-09/F-10/F-11 矩阵 **71 CHECK_PASS**；`git diff --check` exit 0；47 项范围一致、`FORBIDDEN_HITS=0`。
- t3 reviewer 独立复审 verdict=pass：全量 **120 passed in 196.21s**、14 新回归 **14 passed in 55.27s**、ruff 4 项 exit 0、自写隔离 PG 探针 **74 CHECK_PASS**、`git diff --check` exit 0、47 项不变；F-09/F-10/F-11 CLOSED、findings=[]。
- t1 修复者自测（仅参考）：全量 120 passed（180.20s）、ruff 4 项 exit 0、`git diff --check` exit 0。
- T14 未重跑浏览器级真实本地联调；前端 Playwright 6 条是 page.route 全 mock 回归，**不得称真实联调**；T14 真实链路是 FastAPI TestClient + 隔离 PG（89 CHECK_PASS）。T12 的浏览器级联调 25 CHECK_PASS 为上一轮历史证据。

## Validation（t12 历史实测，详情见最终验收矩阵 §3 / T13 报告）

- t3 verifier 独立联合验收（全部 exit 0，0 failed / 0 skipped）：全量 **106 passed in 152.21s**（93 notification_rules + 13 scaffold）；19 finding 回归 **19 passed**；原 t7 F-01 **3 passed**；ruff check/format exit 0；frontend 定向 Vitest **2 files / 21 passed**；tsc 0 diagnostics；lint 0 errors / 6 既有 warnings；build 11233 modules；Playwright **6 passed**；独立隔离 PG probe **12 PASS**；`t6_concurrency_check.py` 3 行 PASS；`t11_gate_probe_assert.py` 6 断言 PASS；**真实本地前后端联调 25 CHECK_PASS**；`git diff --check` exit 0；`git status` 47 项（15 tracked modified + 32 untracked）`T6_SCOPE_SET_EQUAL=True`、`FORBIDDEN_HITS=0`。
- t4/t5 reviewer 独立复审 verdict=pass：t4 106 passed（139.13s）/19 passed（116.80s）/3 passed（13.04s）/ruff exit0/自写 PG 探针 3 PASS；t5 Vitest 2 files 21 passed（20.37s）/tsc/lint/build/Playwright 6 passed（23.1s）。
- 修复者自测（t1/t2 参考）：t1 106 passed + ruff 0；t2 定向 Vitest 21 passed、Playwright 6 passed、全量 Vitest 147 files / 873 passed。
- 未通过/不宣称：`ci-preflight.sh all` exit2（Windows baseline fcntl，79 collection errors）；WSL 全量 pytest exit1（400 failed，无 notification_rules 失败）；mypy 326 baseline errors 非验收项；远端 CI/PR、生产库/迁移/部署/外部 API 未运行。t6 首轮未运行真实 backend 联调（t12 已完成 25 CHECK_PASS，非 mocked）。
- 基线限制：全链 Alembic 到 0124 被 baseline 0036 `public.*` 硬编码阻塞；用 `stamp 20261215_0122_woo_site_coverage → upgrade 0124 → downgrade 0122 → upgrade 0124` 实测；V2 0123 不在基线，仅 `_v2_compat_fixture.py` 专门合成夹具，不称原 0123 回归；隔离 PG 只放行 `notification_p1_test` 且随机 schema+search_path。

## 只读旧工作树、服务与边界

- 只读确认：P1 所有写入仅 P1 工作树。t1 初始主树 37 项（19 modified + 18 untracked）、2d16 25 项、notification-runtime 22 项。t8 末 2d16 仍 25、notification-runtime 仍 22；主树 modified 仍 19，但总项 41（新增 4 个与本 P1 无关的部署/磁盘审查未跟踪文档，创建时间 16:16–17:43，非本任务写入），主树未由本任务改动。
- 后台服务：P1 专用隔离合成 PG 18.7 仍在 127.0.0.1:55432（pgdata 在 t2 工具目录；t2 交接必要验证服务，停止命令见 tools README）；t6 e2e 的 4173 已释放。主树另有既有 vite 5173/node 与 backend python 进程在跑（argv 指向主树，非 P1 测试，本任务未触碰/未停止）。
- `delivery_count=0` 覆盖模拟；无 activation、无 outbox、无投递表/发送器；无新增网络/外发代码。

## Explicitly not implemented / 不宣称

- 激活/启用、事件 outbox、状态指纹、补扫、真实 DWS 业务行读取、真实收件人目录/群白名单、个人发送、投递、其余 11 指标、P2/P3 新表、生产迁移、部署、真实外部 API、old-system 修改。
- 无 `ops_notification_rule_audit`（P2 单独交付）；草稿 history 不是合规审计。
- 原 V2 0123 行为不运行；仅专门合成夹具。
- 无 `git add/commit/push/PR`；负责人执行 Git 发布。`ci-preflight.sh all` 不称 PASS。

## Remaining gate / next

- 无未关闭的审查 finding（F-09～F-11 CLOSED；F-01～F-08 仍 CLOSED）。仍是本地交付：负责人审阅 → 自行执行 Git 提交/PR/合并（未授权 AI 执行）；未部署。
- P2 生产实测（刷新成功/覆盖/延迟、历史 as_of、真实外部验证）与 1560 候选**另列**，不得当作 P1 通过或已批准。
