# 通知指标目录 P1 最终验收矩阵（CAP-01～04 / P1-01～14）

- 日期：2026-12-18
- 当前状态（T14 轮，当前有效）：**Codex 复审 T13 后新发现 F-09（Blocker）/ F-10（High）/ F-11（Medium）→ t1 修复 → t2 verifier 独立联合验收 → t3 reviewer 独立复审 verdict=pass（findings=[]）→ F-09～F-11 全部 CLOSED。最终结论：pass。复核后 CAP-01～04 = 4/4 PASS，P1-01～14 = 14/14 PASS。** 上一轮 t12（F-01～F-08）已全部 CLOSED 并保留为历史（§0.4）。
- 仍为本地交付：未提交、未创建 PR、未合并、未部署、未连接生产；负责人执行 Git 发布。
- 授权：2026-12-18 用户本次直接指令（见数据源决策）。1560 分钟仍是候选、`freshness_max_minutes=null`；真实刷新/覆盖延迟/as_of 补扫留 P2，不阻塞 P1。
- 本轮（T14）证据来源：`T14-VERIFIER-REPORT.md`、`T14-REVIEW-REPORT.md`、`T14-CODEX-FINDINGS-FIX-REPORT.md`、`T15-FINAL-ACCEPTANCE-REPORT.md`、`T14-BACKEND-FIXER-REPORT.md` 与 `t14-verifier-*.log` / `t14-reviewer-*.log` / `t14-prefix-*.log` / `t14-scope.txt` / `t14-new-regression-nodeids.txt`（工作树外证据目录）。注：t2 交付物清单所列 `T14-VERIFICATION-NOTES.md` 实际不存在，以 `T14-VERIFIER-REPORT.md` + `t14-verifier-*.log` 为准。上一轮 t12/t6/t7/t10 材料保留为历史（§6）。
- 基线：`codex/notification-metrics-p1`，base/HEAD `f04cf538fe59ee2283a718ce36c8ae7c6fabf3b5`；P1 专用工作树，47 项未提交变更（15 tracked modified + 32 untracked），HEAD 未变（未 commit）。

## 0. T14 最终验收结论（本轮，当前有效）

- 最终结论：**pass**。
- F-09 / F-10 / F-11：**全部 CLOSED**（t3 reviewer findings=[]，无回归）。F-01～F-08（t12 轮）仍 CLOSED。
- CAP-01～04：**4/4 PASS**；P1-01～14：**14/14 PASS**（t2 verifier 全量复跑 120 passed 无回归）。
- 真实隔离 PostgreSQL 验证：通过（独立 probe 12 PASS、t14 新回归 14 passed、全量 120 passed、roundtrip 89 CHECK_PASS、matrix 71 CHECK_PASS、t3 自写探针 74 CHECK_PASS）。
- 真实 API + 隔离 PG 保存隔离恢复闭环：**已完成**（FastAPI TestClient + fresh 隔离 schema，两轮连续隔离恢复，逐字段一致，见 `T15-FINAL-ACCEPTANCE-REPORT.md` §4）。
- 真实本地前后端联调（浏览器级）：T14 未重跑；T12 的 25 CHECK_PASS 证据为历史（§4）。前端 Playwright 6 条是 page.route 全 mock 回归，不得称真实联调。
- 是否还有影响 P1 交付的缺陷：**无未关闭的 P1 缺陷**。
- 最终 Git 变更范围：47 项（15 tracked modified + 32 untracked），`git diff --check` exit 0，无 .env / old-system / CI / 锁文件。

### 0.1 F-09～F-11 关闭一览（T14）

| Finding | 级别 | 状态 | 修复 owner | reviewer |
|---|---|---|---|---|
| F-09 实际 API 创建草稿隔离后 `QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH` 无法恢复 | Blocker | CLOSED | t1 backend | t3 pass |
| F-10 `keep-existing` 在 `existing is None` 时假解决；批量可能半成功 | High | CLOSED | t1 backend | t3 pass |
| F-11 维护类写操作（restore / resolve-conflict）缺锁后维护状态校验 | Medium | CLOSED | t1 backend | t3 pass |

### 0.2 T14 身份契约与新错误码（文档必读）

- **F-09 身份契约**：新建 metric 草稿统一使用一个 UUID —— **数据库行 `biz_notification_templates.id` == 公开 rule id（API `id`）== `event_key` 的 `nr2_` 后缀**（`router.py:198-201,238` INSERT `"id": new_id`）。公开 API 契约不变（`public_rule`/`read_rule` 仍从 `event_key` 后缀取 id）。
- **历史双 UUID 兼容**：修复前经真实 API 新建的草稿可能保留“DB 行 id ≠ `event_key` 后缀”的双 UUID 形态；此类**合法历史行**仍可 quarantine→restore，原 DB id/event_key 原样保留。快照身份校验只**独立**比较 `record.original_id ↔ original_row.id` 与 `record.event_key ↔ original_row.event_key`（+ `rule_version`），不再从 `original_id` 推导 event_key（`quarantine.py:344-382`）。真正的身份不一致（篡改 id 或 event_key）仍判 `QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH` 并保留 evidence。
- **F-10 新错误码**：`resolve-conflict --resolution keep-existing` 在现有模板行不存在（锁内 `SELECT ... FOR UPDATE` 重查为 None）时拒绝：`NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND`（`quarantine.py:623-637,707-733`）。record 仍为 `conflict`、证据保留、unresolved 不变、不能 end-maintenance；批量先全量预校验再写（无半成功）。
- **F-11 新错误码**：`restore` / `resolve-conflict` 在取共享 advisory lock 后重读维护控制记录（`_require_maintenance_active`，`quarantine.py:157-166,515-522,640-667`）：有效但 `maintenance_on=false` → **`NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE`**；控制记录缺失/非法 → `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`（fail-closed，不重建）。CLI 捕获后 stdout 固定错误码 + exit 1。`begin-maintenance` 合法 `false→true` 仍可；`unresolved>0` 时 `end-maintenance` 被 `NOTIFICATION_RULE_QUARANTINE_UNRESOLVED_RECORDS` 阻断。

逐项根因 / 修复行号 / 修复前后对照 / 原始日志摘录见 `D:/projects/SZZSBJ-notification-p1-tools/T14-CODEX-FINDINGS-FIX-REPORT.md` §2-§6。

### 0.3 T14 复验命令 / 退出码（t2 verifier 独立复跑，权威）

| # | 命令 | exit | 结果 | 日志 |
|---|---|---:|---|---|
| 1 | `wsl.exe -e bash .../t12_verify_backend_tests.sh`（notification_rules + alembic scaffold） | 0 | **120 passed in 180.92s**（120 = 改前 106 + T14 新增 14），0 failed / 0 skipped | `t14-verifier-backend-tests.log` |
| 2 | `wsl.exe -e bash .../t12_verify_alembic_scaffold.sh` | 0 | **13 passed in 3.90s** | `t14-verifier-alembic-scaffold.log` |
| 3 | `wsl.exe -e bash .../t12_verify_finding_regressions.sh`（19 node ids） | 0 | **19 passed in 126.87s** | `t14-verifier-finding-regressions.log` |
| 4 | `wsl.exe -e bash .../t12_verify_t7_f01_regressions.sh`（3 node ids） | 0 | **3 passed in 14.19s** | `t14-verifier-t7-f01-regressions.log` |
| 5 | `wsl.exe -e bash .../t14_verify_new_f09_f11_regressions.sh`（14 new node ids） | 0 | **14 passed in 50.72s** | `t14-verifier-new-f09-f11-regressions.log` |
| 6 | `wsl.exe -e bash .../t12_verify_ruff.sh`（check+format 共 4 命令） | 0 | 4 项均 exit 0 | `t14-verifier-ruff.log` |
| 7 | `wsl.exe -e bash .../t14_verifier_api_roundtrip.sh` | 0 | **89 CHECK_PASS**（真实 FastAPI TestClient + 隔离 PG，两轮连续隔离恢复） | `t14-verifier-api-roundtrip.log` |
| 8 | `wsl.exe -e bash .../t14_verifier_matrix_probe.sh` | 0 | **71 CHECK_PASS**（F-09/F-10/F-11 矩阵） | `t14-verifier-conflict-maintenance-matrix.log` |
| 9 | `wsl.exe -e bash .../t12_verify_isolated_pg_probe.sh` | 0 | `T12_PROBE_ALL_PASS count=12` | `t14-verifier-isolated-pg-probe.log` |
| 9b | `wsl.exe -e bash .../wsl_concurrency.sh` | 0 | 3 行 PASS | `t14-verifier-concurrency-check.log` |
| 9c | `wsl.exe -e bash .../t11_run_gate_probe_assert.sh` | 0 | 6 条断言 PASS | `t14-verifier-gate-probe-assert.log` |
| 10 | frontend 定向 Vitest（2 files） | 0 | **21 passed**, 14.84s | `t14-verifier-frontend-vitest.log` |
| 10b | `tsc -b --pretty false` / `npm run lint` / `npm run build` | 0 / 0 / 0 | 0 diagnostics / 0 errors, 6 既有 warnings / 11233 modules | `t14-verifier-frontend-{tsc,lint,build}.log` |
| 11 | Playwright `e2e/notification-metrics-catalog.spec.ts` | 0 | **6 passed**, 22.4s（mocked 回归） | `t14-verifier-frontend-e2e.log` |
| 12 | `git diff --check`；`git status --porcelain` | 0 | 无输出；47 项（15 tracked modified + 32 untracked），`FORBIDDEN_HITS=0` | `t14-verifier-git-scope.log`、`t14-scope.txt` |

t3 reviewer 独立复跑（非引用）：全量 **120 passed in 196.21s**、14 新回归 **14 passed in 55.27s**、ruff 4 项 exit 0、自写隔离 PG 探针 **74 CHECK_PASS**、`git diff --check` exit 0、47 项不变；verdict=pass（`T14-REVIEW-REPORT.md`、`t14-reviewer-*.log`）。

### 0.4 历史：t12 最终验收结论（已由 T14 覆盖，保留记录）

- 最终结论：**pass**。
- F-01～F-08：**全部 CLOSED**（t4/t5 无新 finding）。
- CAP-01～04：**4/4 PASS**；P1-01～14：**14/14 PASS**（t3 verifier 全量复跑无回归）。
- 真实隔离 PostgreSQL 验证：通过（独立 probe 12 PASS、19 finding 回归、106 全量）。
- 真实本地前后端联调：**已完成**（25 CHECK_PASS，非 mocked，见 §4）。
- 是否还有影响 P1 交付的缺陷：**无未关闭的 P1 缺陷**。
- 最终 Git 变更范围：47 项（15 tracked modified + 32 untracked），`git diff --check` exit 0，无 .env / old-system / CI / 锁文件。

#### F-01～F-08 关闭一览（t12 轮）

| Finding | 级别 | 状态 | 修复 owner | reviewer |
|---|---|---|---|---|
| F-01 隔离恢复可跨类型/跨身份覆盖 | High | CLOSED | t1 backend | t4 pass |
| F-02 维护控制记录缺失时默认放行 | High | CLOSED | t1 backend | t4 pass |
| F-03 CLI 缺实际数据库目标校验 | High | CLOSED | t1 backend | t4 pass |
| F-04 隔离恢复冲突缺解除闭环 | Medium | CLOSED | t1 backend | t4 pass |
| F-05 保存回读失败→误报保存失败、重复创建 | Medium | CLOSED | t2 frontend | t5 pass |
| F-06 已有 metric 草稿目录加载失败后无法恢复 | Medium | CLOSED | t2 frontend | t5 pass |
| F-07 跨类型编辑器限制 | Medium | CLOSED | t2 frontend + t1 backend 回归 | t5 / t4 pass |
| F-08 0124 downgrade 并发检查窗口 | Medium | CLOSED | t1 backend | t4 pass |

逐项根因 / 修复文件及行号 / 对应测试 / 原始日志摘录见 `D:/projects/SZZSBJ-notification-p1-tools/T12-CODEX-FINDINGS-FIX-REPORT.md` §2。

## 1. CAP-01～04（T14 复验；t12 结果保留，本轮无回归）

| ID | T14 结果 | 关键独立证据（本轮 120 passed 全量复跑含原用例） |
|---|---|---|
| CAP-01 | PASS | `test_metric_catalog_router.py::test_zero_approved_catalog_is_empty`、`test_unknown_page_and_include_unapproved_do_not_leak`；`NotificationRulesPanel.test.tsx` 空态绝不请求 `/targets`；E2E `catalog error retry, empty state and no live targets request` |
| CAP-02 | PASS | `test_directory_permission_matrix`（无权限 403；仅目录 200 `data=[]`；双权限 200 唯一 metric；超管 1 条；`scope_fields` 4 项、`condition_fields` 三键、无 `hard_admission_fields`）；`test_single_approved_metric_and_frozen_metadata` |
| CAP-03 | PASS | `test_metric_registry.py::test_metric_rule_validation_error_codes` 与 `test_metric_rule_api_postgresql.py::test_metric_rule_validation_error_codes`（7 参数组）；`test_fields_do_not_add_metric_alert_and_openapi_lists_catalog_routes`；旧 notification 测试 |
| CAP-04 | PASS | `test_metric_engine.py` 全 20 case；`test_http_simulate_contract_and_legacy_shape`；前端 unknown 重试与 E2E 模拟；`delivery_count==0` |

## 2. P1-01～14（T14 复验；全量 120 passed 复跑无回归）

| ID | T14 结果 | 关键独立证据 |
|---|---|---|
| P1-01 | PASS | `test_save_read_update_restore_roundtrip`；`test_positive_match_and_contract_fields`；`test_rendered_template_only_uses_catalog_fields`；`NotificationRulesPanel.test.tsx::saves an enabled=false draft and re-reads it` |
| P1-02 | PASS | `NotificationRulesPanel.test.tsx::derives condition defaults and operators from the catalog and resets on metric switch`；E2E 切换确认重置 |
| P1-03 | PASS | `NotificationRulesPanel.test.tsx::shows a catalog load error and recovers after retry`；E2E catalog error retry |
| P1-04 | PASS | `test_enabled_true_is_409_before_any_write`（409 `NOTIFICATION_METRICS_DISABLED`，DB 无写）；Vitest/E2E 无启用按钮断言 |
| P1-05 | PASS（边界明确） | `test_legacy_simulate_shape_is_unchanged` 等旧 notification 测试；`test_v2_compat_fixture.py::test_v2_compat_fixture_is_unchanged_by_quarantine`。**原 V2 0123 不在基线，仅专门合成夹具；不宣称原 0123 回归** |
| P1-06 | PASS | `test_quarantine_only_metric_rows_and_record_shape`；`test_quarantine_failure_rolls_back_everything` |
| P1-07 | PASS | `test_legacy_reader_and_legacy_endpoints_after_quarantine`（隔离前 RULE_STORAGE_CORRUPT、隔离后正常） |
| P1-08 | PASS | 同 `test_legacy_reader_and_legacy_endpoints_after_quarantine`（legacy templates 不列、queue `metric_alert` 422 EVENT_NOT_ALLOWED） |
| P1-09 | PASS | `test_restore_version_conflicts_are_recorded_not_silently_overwritten`（4 冲突场景）；T14 新增 F-10 缺失目标/批量原子/锁内重查 3 条 |
| P1-10 | PASS | `test_notification_rule_quarantine_cli.py::test_cli_guards_and_full_flow`；`test_quarantine_only_metric_rows...` 幂等；`t14-verifier-concurrency-check.log`（3 行 PASS）；T14 新增 CLI 3 条（restore/resolve NOT_ACTIVE + begin false→true） |
| P1-11 | PASS | 同 CAP-02 `test_directory_permission_matrix`；`test_metric_read_paths_recheck_source_permission` |
| P1-12 | PASS | `test_save_read_update_restore_roundtrip` 与 CAP-03 两组 422 参数组 |
| P1-13 | PASS | 同 P1-04 `test_enabled_true_is_409_before_any_write`；前端无 enable 入口 |
| P1-14 | PASS | `test_migration_0122_0124_roundtrip_and_schema`；`test_downgrade_refuses_with_records_or_active_maintenance`；`test_missing_migration_is_409_storage_unavailable` |

## 3. 历史：t12 复验命令 / 退出码 / passed / failed / skipped（t3 verifier 独立复跑，已被 T14 覆盖；T14 权威命令见 §0.3）

| # | 命令 | exit | 结果 | 日志 |
|---|---|---|---:|---|
| 1 | `uv run --frozen pytest tests/modules/notification_rules tests/db/test_alembic_scaffold.py -q -rs` | 0 | **106 passed in 152.21s**（93 notification_rules + 13 scaffold），0 failed / 0 skipped | `t12-verifier-backend-tests.log` |
| 2 | `uv run --frozen pytest tests/db/test_alembic_scaffold.py -q -rs` | 0 | **13 passed in 4.32s**；0 failed / 0 skipped | `t12-verifier-alembic-scaffold.log` |
| 3 | 19 个 finding 回归 node id `pytest -v --tb=short` | 0 | **19 passed in 120.68s**；0 failed / 0 skipped | `t12-verifier-finding-regressions.log` |
| 4 | 原 t7 F-01 3 个 node id | 0 | **3 passed in 12.88s**；0 failed / 0 skipped | `t12-verifier-t7-f01-regressions.log` |
| 5 | `ruff check app/modules/notification_rules tests/modules/notification_rules`；`ruff format --check ...` | 0 / 0 | `All checks passed!` / `18 files already formatted` | `t12-verifier-ruff.log` |
| 5c | ruff check / format on scripts + 0124 migration | 0 / 0 | `All checks passed!` / `2 files already formatted` | `t12-verifier-ruff.log` |
| 6 | frontend 定向 Vitest（`NotificationRulesPanel.test.tsx` + `notificationRulesApi.test.ts`） | 0 | **2 files / 21 tests passed**, 18.45s，0 failed / 0 skipped | `t12-verifier-frontend-vitest.log` |
| 7a | `npx.cmd tsc -b --pretty false` | 0 | 0 diagnostics | `t12-verifier-frontend-tsc.log` |
| 7b | `npm.cmd run lint` | 0 | 0 errors, 6 既有 warnings | `t12-verifier-frontend-lint.log` |
| 7c | `npm.cmd run build` | 0 | 11233 modules transformed，built 1.50s | `t12-verifier-frontend-build.log` |
| 8 | Playwright `e2e/notification-metrics-catalog.spec.ts` | 0 | **6 passed in 23.4s**；0 failed / 0 skipped | `t12-verifier-frontend-e2e.log` |
| 9 | 独立隔离 PG probe `t12_verify_isolated_pg_probe.py` | 0 | `T12_PROBE_ALL_PASS count=12` | `t12-verifier-isolated-pg-probe.log` |
| 9b | `t6_concurrency_check.py` | 0 | 3 行 PASS | `t12-verifier-concurrency-check.log` |
| 9c | `t11_gate_probe_assert.py` | 0 | 6 条断言 PASS（version 不变） | `t12-verifier-gate-probe-assert.log` |
| 10 | `cd D:/projects/SZZSBJ-notification-p1 && git diff --check` | 0 | 无输出 | `t12-verifier-git-scope.log` |
| 10b | `git status --porcelain` | 0 | 47 项（15 tracked modified + 32 untracked）；`T6_SCOPE_SET_EQUAL=True`；`FORBIDDEN_HITS=0` | `t12-scope.txt` |
| 11 | 真实本地前后端联调 | 0 | **25 CHECK_PASS**；`T12_LIVE_JOINT_TEST_ALL_PASS checks=25` | `t12-verifier-live-joint-test.log` |

附：`t12-verifier-collection.log` = `106 tests collected in 7.13s`。本轮无 failed / skipped。
独立复审复跑（t4 后端：106 passed 139.13s、19 passed 116.80s、3 passed 13.04s、ruff exit 0、自写 PG 探针 3 PASS，verdict=pass；t5 前端：Vitest 2 files/21 passed 20.37s、tsc、lint 0e/6w、build、Playwright 6 passed 23.1s，verdict=pass）见 `T12-REVIEW-REPORT.md`。

## 4. 真实 PG vs mock / 合成 + 真实本地联调

- **T14（当前）**：真实隔离 PostgreSQL 覆盖全量 120 passed 中的后端 PG 用例、19 finding 回归、t7 F-01 3 条、T14 新增 14 条、独立 probe 12 条、concurrency 3 行、gate 6 条、roundtrip 89 CHECK_PASS、matrix 71 CHECK_PASS、t3 自写探针 74 CHECK_PASS。**T14 真实 API + 隔离 PG 闭环已完成**（FastAPI TestClient + fresh 隔离 schema，两轮连续隔离恢复，逐字段一致；见 `T15-FINAL-ACCEPTANCE-REPORT.md` §4）。T14 **未重跑**浏览器级真实本地联调；前端 Vitest/Playwright 为 mock/合成。T12 的浏览器级联调（下述）为上一轮历史证据。

- **真实隔离 PostgreSQL（PG 18.7，`notification_p1_test` 同库随机 schema）**：106 passed 主运行中的后端 PG 用例、19 finding 回归、t7 F-01 3 条、probe 12 条、t6 concurrency、t11 gate assert、live joint test 的 API 调用。
- **mock / 合成（非真实 PG）**：frontend Vitest（jsdom + mocked backendRequest）、Playwright `e2e/*.spec.ts`（page.route 全 mock；**不得称真实联调**）、`test_metric_engine.py`/`test_metric_registry.py` 纯单元、`test_metric_catalog_router` monkeypatch 目录、live joint 的合成账号与合成样本 facts。
- **真实本地前后端联调：已完成（非 mocked，`t12-verifier-live-joint-test.log`，25 CHECK_PASS）**：Chromium → Vite dev 4173 → `/#/settings/business-config` 通知规则 tab → URL 重写 → 真实 uvicorn 8011 → 真实隔离 PG；唯一 mock 层为身份 dependency override + 合成 app_users 行，无业务 API stub。覆盖 GET /pages、GET /metrics、新建草稿、保存回读、PUT v2、versions、restore、三态 simulate、缺权限 403、无启用入口、无 `/targets`（0）、delivery_count [0,0,0]。限制：live schema 仅最小表（无关接口 500，不属验收项）；身份为合成账号。

## 5. 修复新增能力（文档必读；T14 见 §0.2，t12 保留如下）

- 冲突解除 CLI（F-04）：`resolve-conflict --resolution keep-existing | restore-original [--record-id <id>] [--confirm-restore-original] --actor <操作者> --reason <理由> --confirm-isolated`。新增 restore_status：`conflict_kept_existing`、`conflict_restored_original`。`conflict` 不能静默覆盖；`restore-original` 必须 `--confirm-restore-original` 且仅限同 identity/同 metric/合法文档的冲突；非法冲突 → `NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE`。全部解决（unresolved=0）后 `end-maintenance` 成功、草稿写入恢复。
- 新错误码（F-02）：`NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID` — `ops_notification_rule_maintenance` 控制记录缺失或非法时 fail closed（409），`set_maintenance` 不再 upsert 重建；`storage_ready` 缺失仍 `NOTIFICATION_STORAGE_UNAVAILABLE`。
- CLI 目标校验（F-03）：CLI 在写操作前校验解析后的 SQLAlchemy URL（driver `postgresql+psycopg`、database/username `notification_p1_test`、host ∈ {127.0.0.1, localhost, ::1, 172.21.192.1}、port 55432、query 只允许 `options=-csearch_path=nrq_*`）；错误目标 exit 2 + 固定 stdout 错误码，不输出密码/完整 URL。
- 0124 downgrade 锁（F-08）：downgrade 先取 `pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))` 与写入同一事务锁，取锁后重查；有隔离记录 → `NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT`；控制记录缺失 → `NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`；maintenance_on=true → `NOTIFICATION_RULE_MAINTENANCE_ACTIVE`；拒绝时 version 保持 0124。

## 6. 历史（t7/t6/t12 轮材料，保留记录；当前有效状态见 §0）

### 6.1 t7 F-01 → t9 修复 → t11 复跑 → t10 复审关闭

- t7（reviewer）发现 F-01 blocker：legacy 形状 payload + 既有 metric 规则 id 的 PUT 可绕过维护停写门禁（`router.save_rule` 只看 incoming RuleSpec 是否 metric）；同源 restore 可绕过。t7 的 needs_revision 是真实 finding，不写成通过。
- t9（backend）修复：router.py 在更新事务内先取同一 `notification_rule_quarantine` advisory lock、FOR UPDATE 读既有行/decode；existing 或 incoming 任一为 metric 即走 `_check_metric_write_gate`；跨型 metric↔legacy 改写/restore 统一 422 `NOTIFICATION_METRIC_EVENT_MISMATCH`。t11（verifier）独立复跑 **89 passed**；t10（reviewer）独立复跑 89 passed 并 verdict=pass，F-01 CLOSED。
- 说明：t7/t10 的 F-01 是「维护停写门禁被 legacy payload 绕过」的 blocker；t12 轮的 F-01 是 **另一个** finding（隔离恢复跨类型/跨身份覆盖），编号沿用 Codex 第二轮 needs_revision 原文，不可与 t7 的 F-01 混同。t12 轮原 t7 F-01 的 3 个回归仍 3 passed（`t12-verifier-t7-f01-regressions.log`）。

### 6.2 t6 首轮独立验收（已由 t12 复验覆盖）

- t6 独立复跑：notification 73 passed + scaffold 13 = 86 passed；目标 Vitest 4 files/19 tests passed；tsc/lint/build 0；Playwright 3 passed；`t6_concurrency_check.py` PASS；`t6_extra_checks.py` PASS；`ci-preflight.sh rules` PASS、`frontend` PASS。
- t11 F-01 修复后独立复跑 combined 89 passed in 73.18s（+3 回归）；`t11-gate-probe-assert.log` 6 条断言 PASS；t10 reviewer 89 passed、`t10_verify_probe.py` 全 PASS。
- 未通过/不宣称：`ci-preflight.sh all` exit2（Windows baseline fcntl，79 collection errors）；WSL 全量 pytest exit1（400 failed，无 notification_rules 失败）；mypy 326 baseline errors 非验收项；t6 首轮时未运行真实 backend 联调（E2E mocked，t12 已完成真实联调，见 §4）；远端 CI/PR、生产库/迁移/部署/外部 API 未运行。
- 基线限制：全链 Alembic 到 0124 被 baseline 0036 `public.*` 硬编码阻塞；用 `stamp 20261215_0122_woo_site_coverage → upgrade 0124 → downgrade 0122 → upgrade 0124` 实测；V2 0123 不在基线，仅 `_v2_compat_fixture.py` 专门合成夹具，不称原 0123 回归；隔离 PG 只放行 `notification_p1_test` 且随机 schema+search_path。

## 7. 必须保留的边界 / 未宣称通过

- 全链 Alembic 到 0124 被 baseline **0036** `public.*` 硬编码阻塞；用 `alembic stamp 20261215_0122_woo_site_coverage → upgrade 0124 → downgrade 0122 → upgrade 0124` 实测。**不称全链通过**。
- V2 **0123 不在本指定提交基线**：仅 `_v2_compat_fixture.py` 专门合成夹具；**不称原 0123 回归**。
- `ci-preflight.sh all` Windows exit2（baseline fcntl）**不称 PASS**；`rules`/`frontend` PASS。WSL 全量 pytest exit 1 不称通过。
- 未运行：远端 CI/PR、真实外部 API、生产数据库/迁移/部署、真实外发。
- 1560 分钟为候选；`freshness_max_minutes=null`。P2 的实际刷新、覆盖、延迟、历史 as_of 补扫识别不因本报告解锁。
- 所有 CAP/P1 用例投递数必须=0；无新事件、无 activation、无投递表/发送器。唯一指标 `pmc_purchase_board.overdue_purchase_order`；不启用真实通知；P2/P3 未做。
- 服务清点：未发现 P1 测试遗留的临时 E2E/web 服务。P1 专用隔离 PG（127.0.0.1:55432）仍运行，作为交接的必要验证服务（停止命令见 tools README）。主树另有既有 vite 5173/node 与 backend 进程在跑，不属于 P1 测试，本任务未触碰、未停止。
