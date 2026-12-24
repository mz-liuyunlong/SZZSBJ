# 通知规则字段覆盖 最终集成与交付交接（CODEX_HANDOFF）

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FC-HANDOFF-001 |
| 任务 | t6 — 通知规则字段覆盖：最终集成与交付（文档 + 验收清单） |
| 团队 | notification-studio-field-coverage |
| 作者 | integrator（集成与交付） |
| 日期 | 2026-12-24 |
| 基线 | git HEAD 232f970c（工作区含 t1~t5 未提交交付） |
| 状态 | 最终集成完成；t5 质量评审 verdict=pass；可交付 |

本文件是「设置 → 业务配置 → 通知规则（通知规则中心 V2）」字段覆盖优化的最终交接：诉求 1（选择前端映射的数据源页面后，字段下拉未覆盖该页面列表全部字段）已定位并修复；诉求 2（跨界面告警配置）只给方案、未改代码。

## Done

- **诉求 1 — 已修复（t1→t3→t4→t5）**：根因是条件字段 `options=Object.keys(data.pages[k])`（`frontend/src/pages/settings/NotificationStudio.tsx:413`、`:1352-1360`），`data.pages=studio_sources.DATA`（`studio_api.py:188-189`），手写 `DATA` 只有 56 个字段、`QUERIES` 投影同窄，与 8 页列表列目录（209 列）不对齐。已按 t1 规格把 `DATA` 56 → 124（+68，逐页 15/9/16/30/24/4/10/16），同页同源补 `QUERIES` 的 SELECT 投影/同表算式派生，修 `warehouse_inventory_alert` 的 copy 时点，条件字段 Select 加 `showSearch` + `optionFilterProp="label"`，并补测试与文档。t4 独立验证 PASS（无 FAIL），t5 质量评审 verdict=pass（R-01~R-15 15/15 PASS，AC-01~AC-14 14/14 PASS，无 blocker/high，3 条 low 非阻断）。
- **诉求 2 — 只给方案、未改代码（t2）**：`docs/design/notification-cross-page-alert-proposal.md`（322 行）。列清「跨界面」的候选含义与待确认定义，现状约束（`Spec.k` 单一页面键、`evaluate` 单行单页、`scoped_source` 单源、`SCAN_LIMIT` 10000、`maxAge` 等），A/B/C 方案对比（另 D 汇总对照），推荐最小可行路线为「跨页复合数据源注册」并分期，附数据源决策门（AGENTS.md §11.1）、验收与回滚、待负责人决策 Q-01..Q-10。**未实施、未改代码、仅作参考。**
- **t6 最终集成**：核对整体 diff 与边界（见下）；确认并补齐三份对外文档的字段覆盖说明；产出本交接（NSC-FC-HANDOFF-001）。

### t1~t5 结论与证据汇总

| 任务 | kind | 状态 / 结论 | 核心证据 | 交付文档 |
|---|---|---|---|---:|
| t1 现状审计与需求规格 | requirements | completed，verdict=pass | 根因链 `NotificationStudio.tsx:413`/`:1352-1360` → `studio_api.py:188-189` → `studio_sources.DATA` 56 字段；8 页 209 列：25 直接可选 / 2 部分 / 182 缺失；68 条本轮候选逐项台账（键/标签/类型/来源列/单位/示例/初值/运算符/理由）；R-01~R-15、AC-01~AC-14；文件白名单与边界 | requirements.md（769 行 / 107,031 B） |
| t2 跨界面告警方案 | work | completed（只读方案） | 至少 3 案对比 + 推荐路线 + Q-01..Q-10 + 现状约束 file:line；明确「未实施、未改代码」 | notification-cross-page-alert-proposal.md（322 行 / 40,013 B） |
| t3 字段覆盖实现 | implementation | completed | `DATA` 56→124（逐页 15/9/16/30/24/4/10/16）、`QUERIES` 同源投影、INVENTORY=LISTING 16=16、前端 Select +`showSearch`/`optionFilterProp="label"`；新增 6 个后端用例 + 4 个前端用例 | implementation.md（128 行 / 13,473 B） |
| t4 独立验证 | verification | **PASS**（无 FAIL） | 独立复跑：pytest 13 passed / 2 skipped、ruff 通过、vitest 4 passed (4)、npm run build exit0；独立核对 68 新键=§3.1 台账（缺0/多0）、旧 56 metadata 不变、AC-01~AC-14 27/27 断言通过、未知字段仍 `invalid page field` | verification.md（229 行 / 19,631 B） |
| t5 质量评审 | review | **verdict=pass** | R-01~R-15 15/15 PASS、AC-01~AC-14 14/14 PASS；0 blocker/high，3 low 非阻断 F-01~F-03；独立复跑同结论；未改实现文件 | review.md（232 行 / 20,126 B） |

### 质量门状态（t6 读 `.agent-teams/notification-studio-field-coverage/team.json`，只读）

| 任务 | 状态 | verdict |
|---|---|---:|
| t1 | completed | pass |
| t2 | completed | — |
| t3 | completed | — |
| t4 | completed | — |
| t5 | completed | pass |
| t6 | 本任务（提交 completed） | — |

**全部质量任务 terminal 且 review verdict=pass → 满足。**

### 交付级关键数字（t4/t5 独立复算一致、t6 复跑一致）

- `studio_sources.DATA`：56 → 124；逐页 `[15, 9, 16, 30, 24, 4, 10, 16]`；新增 68 = t1 §3.1 台账（missing 0 / extra 0）。
- 既有 56 个键的键序与 metadata（label/unit/sample/initial/op/choices）不变；8 个 `DATA`/`QUERIES` 页面 key 同序相等，`len(DATA)==8`。
- 新增字段全部来自既有列 SELECT 投影或同表算式派生：无新表、无新 join（JOIN 1→1、FROM 9→9）、无 `SELECT *`、无数据库迁移。
- `warehouse_inventory_alert` 与 `products_listing_management` 同键同 metadata（16=16，含 `average_rating` 平均评分、`review_count` 评论数）；`warehouse_wfs_fee_alert` 4 字段未动、本轮新增 0。
- `Spec.validate_config` 接受新字段/messageFields/正文新 label；未知字段/非法 choices/数值/变量仍被拒（AC-14 `ValueError: invalid page field`）。
- 前端只改「条件字段」Select 两行（`showSearch`、`optionFilterProp="label"`），`fields(k)=Object.keys(data.pages[k])` 来源未改。

## Files changed

### t6 本轮（inScope，4 个文件）

| 文件 | 动作 | 说明 |
|---|---|---|
| `docs/delivery/notification-studio-field-coverage-handoff.md` | 新增 | 本交接文档（NSC-FC-HANDOFF-001） |
| `docs/api/notification-studio.md` | 追加 | 「字段覆盖（2026-12-24）」段补逐页字段数（前→后）与验收指引（+2/-0 行） |
| `docs/data-sources/decisions/notification-studio.md` | 追加 | 2026-12-24 条补逐页新增字段数与验收指引（+2/-0 行） |
| `frontend/public/help/notification-studio.html` | 追加 | 提示消息展示字段与「插入变量」同样可选新增字段（+1/-1 行） |

### 整条交付链（t1~t6）文件清单（13 个）

| # | 任务 | 文件 | 类型 | 变更量 |
|---:|---|---|---|---:|
| 1 | t1 | `docs/delivery/notification-studio-field-coverage-requirements.md` | 新增 | 769 行 / 107,031 B |
| 2 | t2 | `docs/design/notification-cross-page-alert-proposal.md` | 新增 | 322 行 / 40,013 B |
| 3 | t3 | `backend/app/modules/notification_rules/studio_sources.py` | 修改 | +155 / -9 |
| 4 | t3 | `backend/tests/modules/notification_rules/test_studio.py` | 修改 | +393 / -1 |
| 5 | t3 | `frontend/src/pages/settings/NotificationStudio.tsx` | 修改 | +2 / -0 |
| 6 | t3 | `frontend/src/pages/settings/NotificationStudio.test.tsx` | 新增 | 135 行 / 4,889 B |
| 7 | t3 + t6 | `docs/api/notification-studio.md` | 修改 | t3 +6/-2；t6 +2/-0（累计 +8 / -2） |
| 8 | t3 + t6 | `docs/data-sources/decisions/notification-studio.md` | 修改 | t3 +5/-1；t6 +2/-0（累计 +7 / -1） |
| 9 | t3 + t6 | `frontend/public/help/notification-studio.html` | 修改 | t3 +1/-1；t6 +1/-1（累计 +2 / -2） |
| 10 | t3 | `docs/delivery/notification-studio-field-coverage-implementation.md` | 新增 | 128 行 / 13,473 B |
| 11 | t4 | `docs/delivery/notification-studio-field-coverage-verification.md` | 新增 | 229 行 / 19,631 B |
| 12 | t5 | `docs/delivery/notification-studio-field-coverage-review.md` | 新增 | 232 行 / 20,126 B |
| 13 | t6 | `docs/delivery/notification-studio-field-coverage-handoff.md` | 新增 | 本文件 |

`git diff --stat`（6 个 tracked 修改文件，t6 后）：**6 files changed, 567 insertions(+), 15 deletions(-)**；另有 7 个新增（untracked）交付文件（含本文件）。

### 整体 diff 与边界审计（t6 实测）

| 检查项 | 结果 |
|---|---|
| t6 自身改动 | 4 个文件，全部在 t6 inScope 内（上表）：3 份文档追加 + handoff 新增；未改 backend/、frontend/src/、old-system/、backend/alembic/ |
| t1~t5 归属文件 | 12 个，全部在各任务 inScope 内（t3 的 8 个 ⊆ t1 §5.1 白名单；t1 requirements、t2 proposal、t4 verification、t5 review 是各自 inScope 的交付文档）；无白名单外文件 |
| old-system 零修改 | `git diff --name-only -- old-system` 为空；`git status --short -- old-system` 为空 |
| 无 alembic 迁移 | `git diff --name-only -- backend/alembic` 为空；无新增 alembic versions 文件 |
| 无密钥 | `git diff` 特征新增行 secret 模式（api_key/secret/password/token/sk-.../PRIVATE KEY）0 命中；`git status --short -- .env .env.*` 为空 |
| 无越界 | 无 out-of-scope 文件；特征文件均落在 §5.1 白名单或 t6 inScope |
| 归属方法 | mtime ≥ 团队创建 2026-12-24 00:12:19 且内容相关；全量 `git status --porcelain=v1 -uall` 36 条 = 本交付 12 条（t6 后 13 条）+ 既有 24 条 |
| 既有无关改动（不得混入） | 5 个 modified 早于团队启动：`.gitignore` 12-21 14:45、`backend/app/main.py` 12-21 14:47、`docs/business-rules/navigation-spec.md` 12-23 20:07、`frontend/src/config/navigation.ts` 12-23 19:55、`frontend/src/layouts/components/secondaryMenuItems.test.tsx` 12-23 19:56；另有 19 个既有 untracked（exports/*、docs/delivery/sales-menu-merge-20261223.md 等）。**非本团队产物，未触碰，不计入本交付 diff。** |
| 评审一致性（sha256） | t5 reviewedArtifacts 8 项在 t6 起点逐个重算一致（未漂移）；t6 只对 3 份文档追加说明，这 3 项 sha256 变化如下，其余 5 项（studio_sources.py、test_studio.py、NotificationStudio.tsx、NotificationStudio.test.tsx、implementation.md）不变 |

t6 前后 sha256（同一文件：t5 评审时 → t6 完成后）：

| 文件 | t5 reviewedArtifacts sha256 | t6 后 sha256 |
|---|---|---|
| `docs/api/notification-studio.md` | b66c34457fe207b3603c722c689c8d835c3ae6468634d67997983f1b103a4aa9 | cd6f09ce3434565a72b7a4fdd9407f187d7f74397175f15c43fa5901a2dcdf4b |
| `docs/data-sources/decisions/notification-studio.md` | 873b9e2948bf0d17417f7e96c1aa486e92702c9b6bb0d74aa9d72c628d760462 | ed09997a3676e4911dd3cb18123f2d46b692999059a916168021f9adfdcf9acb |
| `frontend/public/help/notification-studio.html` | 74af264d2045ef71d4c20272f57e720a1fb355127ed2bbfc709276e17c897307 | a0ac9efbaf92c59e18d8df75fc12eb581666601e4b98a6b3c00082f6302c851a |

未变的 5 项：studio_sources.py `741af2ed...f4ff14`、test_studio.py `4032e74b...50bbb9`、NotificationStudio.tsx `9e5ee8ed...a74dc3`、NotificationStudio.test.tsx `131bde4c...271fe9`、implementation.md `9f382591...528dea`。t6 的文档追加只增补验收指引与逐页计数，不改字段口径或实现陈述。

## Commands run

t6 集成审计（工作目录 `<repo-root>`）：

| # | 命令 | exit | 结果 |
|---:|---|---:|---|
| 1 | `git status --porcelain=v1 -uall` + Python 归类脚本（`%TEMP%\audit_t6.py`） | 0 | 36 条 = 本交付 12 条 + 既有 24 条；t6 后新增 handoff 成 13 条 |
| 2 | `git diff --stat -- <6 个 tracked 特征文件>` / `git diff --numstat` | 0 | 6 files changed, 567 insertions(+), 15 deletions(-)（t6 后）；t6 前 562/14 |
| 3 | `git diff --name-only -- old-system backend/alembic`；`git status --short -- old-system backend/alembic .env .env.*` | 0 | 均为空 → old-system 零修改、无迁移、无 .env |
| 4 | 特征 diff 新增行 secret 正则扫描（api_key/secret/password/token/sk-/PRIVATE KEY） | 0 | 0 命中 |
| 5 | sha256 重算并与 t5 reviewedArtifacts 比较（Python） | 0 | t6 前 8/8 OK；t6 后 5/8 不变 + 3 文档按设计变化（见上表） |
| 6 | 读 `.agent-teams/.../team.json`（只读）列任务状态 | 0 | t1 completed pass / t2 completed / t3 completed / t4 completed / t5 completed pass / t6 in_progress（提交前） |
| 7 | 逐文件行数/字节（Python） | 0 | requirements 769/107031、proposal 322/40013、impl 128/13473、ver 229/19631、rev 232/20126、test.tsx 135/4889 |
| 8 | `git diff -- docs/api/notification-studio.md docs/data-sources/decisions/notification-studio.md frontend/public/help/notification-studio.html` | 0 | 复核 t6 追加：相对 t3 后 +5/-1 行（含 t3 累计 3 files changed, 17 insertions(+), 5 deletions(-)） |

复跑（t6 在集成后重跑，结果与 t4/t5 一致）：

| # | 命令 | exit | 结果 |
|---:|---|---:|---|
| 9 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `13 passed, 2 skipped in 1.01s` |
| 10 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` |
| 11 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` |
| 12 | `cd frontend && cmd /c "npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx"` | 0 | `Test Files 1 passed (1)` / `Tests 4 passed (4)` |
| 13 | `cd frontend && cmd /c "npm.cmd run build"` | 0 | `tsc -b && vite build`；11245 modules transformed；`✓ built in 1.30s`；仅既有 chunk 体积 warning |

> 备注：Windows 下 `npx.ps1` 被 ExecutionPolicy 阻止，用等价的 `npx.cmd`/`npm.cmd`；直接 `npx.cmd vitest` 会把 jsdom stderr 噪声当 NativeCommandError，故用 `cmd /c` 取真实 exit code 0（同 t4/t5）。

## Tests run

| 测试 / 检查 | 本轮（t6）结果 | 来源 |
|---|---|---|
| backend `test_studio.py` | **13 passed, 2 skipped**，exit 0（1.01s） | t4/t5 同：13/2；t3 基线 7 passed / 2 skipped + 6 新用例 |
| backend ruff check / format --check | exit 0 / exit 0 | t4/t5 同 |
| frontend `NotificationStudio.test.tsx` | **4 passed (4)**，Test Files 1 passed | t4/t5 同 |
| frontend `npm run build` | exit 0（11245 modules，built 1.30s） | t4/t5 同 |
| t4 补充（非合同必需） | backend notification_rules 目录 64 passed / 42 skipped；frontend settings 10 files / 53 passed；eslint exit 0 | t4 §2 补充 |
| t4 独立断言 | AC-01~AC-14 27 条期望断言 0 失败 | verification.md §4 |
| t5 独立核对 | R-01~R-15 15/15 PASS、AC-01~AC-14 14/14 PASS | review.md §3/§4 |

**未验证项（不得当作已验）**：

- **2 个 PostgreSQL 用例 SKIPPED**：`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`（需 `APP_ENV=test` + `TEST_DATABASE_URL`，`_pg_support.py:26` 基线逻辑）。新增 `QUERIES` 的 SELECT **未在真 Postgres 执行**，只做了静态核对（SELECT 别名解析、44 个源列 token 全在、派生式文本、模型列类型）。→ 残余风险：PG 运行期类型/函数/列名错误可能未被发现。有 PG 环境时请复跑这 2 个用例。
- **无真实 HTTP 接口回放**（`GET pages=DATA` 只读确认 `studio_api.py:188-189` 未改 + 直接 import `DATA` 验证）；**无浏览器 E2E**（本轮未要求）。
- 未做全量仓库测试：`pytest tests/modules/notification_rules` 整目录在 Windows 因 fcntl（`app/integrations/walmart/scan_recovery.py`）2 个无关 metric 文件 collection error；排除后 64 passed / 42 skipped（t4 补充）。
- 未逐条复核 t1 §3.2「不纳入」理由（只核字段集合一致）；未逐字审全量文档语义。
- t1 §3.1 M-INV-10 `review_count` 的「建议运算符 小于」与 R-04/R-08 矛盾（F-01）：t3 按兼容性优先保留「大于」，不判 FAIL；建议下一轮修订 t1 文本。

**残余风险（低，不改变 verdict）**：

- `sample/initial/op` 是 UI 演示合成值，不是业务阈值（D-03）；使用方不应依赖。
- `warehouse_wfs_fee_alert` 本轮 0 新增（D-01，数据源待重审）；`warehouse_inventory_alert` 无自有页面组件、沿用 Listing 当前快照（D-02）—— t1 已明示的诚实缺口，非本轮缺陷。
- 新派生列按 §3.1 ×100 口径；`nullif(...,0)` 防除零；`Parameter.initial` 由 `int` 放宽 `int | float`（F-02 必要适配，旧 56 条全 int、model_dump 未变）。
- 工作区有 24 条早于团队启动的既有未提交改动；提交时只应 add 本交付 13 个文件，勿把它们混入。
- 无权限模型改动、无数据库迁移、无外部调用、无生产部署。

## Context / docs checked

- `docs/delivery/notification-studio-field-coverage-requirements.md`（t1，NSC-FC-REQ-001，769 行）：§1 根因、§2 覆盖矩阵、§3.1 的 68 条台账、§4.1 R-01~R-15、§4.2 AC-01~AC-14、§5.1 白名单、§5.2 文档更新清单、§5.3 边界、§6 风险/决策项。
- `docs/delivery/notification-studio-field-coverage-implementation.md`（t3，NSC-FC-IMPL-001，128 行）
- `docs/delivery/notification-studio-field-coverage-verification.md`（t4，NSC-FC-VER-001，229 行）
- `docs/delivery/notification-studio-field-coverage-review.md`（t5，NSC-FC-REV-001，232 行）
- `docs/design/notification-cross-page-alert-proposal.md`（t2，322 行，只读方案）
- 三份对外文档全文与 diff：`docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`
- `AGENTS.md` §2/§4 边界、§17 完成报告格式（本文件按此格式）
- `.agent-teams/notification-studio-field-coverage/team.json`（只读诊断：任务状态、reviewedArtifacts/sha256）
- 基线 git HEAD `232f970c`；工作区 mtime 归因（团队创建 2026-12-24 00:12:19）
- 未使用外部 Skill / Context7（本轮无第三方库新用法）。

## Risk check

- 是否修改 `old-system/`：**否**（`git diff --name-only -- old-system` 空、`git status --short -- old-system` 空）
- 是否连接数据库：**否**（只跑单元测试；2 个 PG 用例 SKIPPED）
- 是否修改 `.env` / 密钥：**否**（`.env*` 无改动；特征 diff secret 扫描 0 命中）
- 是否调用外部 API：**否**
- 是否影响权限：**否**（未改权限模型）
- 是否影响数据库迁移：**否**（无 alembic 改动/新文件；无新表新列）
- 是否使用外部 Skill：**否**
- 是否做生产部署：**否**
- 是否越界：**否**（t6 只改 4 个 inScope 路径；t1~t5 归属 12 文件均在各任务 inScope 内，t3 的 8 个 ⊆ §5.1 白名单）
- 回归：既有 56 字段 metadata/顺序不变；`studio_api.py`/`studio_runtime.py`/`navigation.ts`/`notificationStudio.ts` 无 diff。
- 遗留：见上「未验证项」「残余风险」（PG 未实测、无真实 HTTP/E2E、WFS 0 新增待数据源决策、sample/initial 非业务阈值）。

## Acceptance checklist

t6 合同验收：

- [x] **核对最终 diff 只含 inScope 文件**：t6 只改 4 个 inScope 文件（handoff 新增 + 3 文档追加）；t1~t5 归属 12 文件均在各任务 inScope 内（t3 的 8 个 ⊆ t1 §5.1 白名单）；无越界。
- [x] **old-system 零修改、无 alembic 迁移、无密钥**：三条命令均空/0 命中（见上）。
- [x] **确认/补齐最终文档的字段覆盖说明**：`docs/api/notification-studio.md`「字段覆盖（2026-12-24）」段（含逐页字段数前→后）；`docs/data-sources/decisions/notification-studio.md` 2026-12-24 条（逐页新增数）；`frontend/public/help/notification-studio.html` 条件字段搜索/新增字段提示。
- [x] **交付 handoff**：本文件含 Done / Files changed / Commands run / Tests run / Context / Risk check / Acceptance checklist / Next step。
- [x] **全部质量任务 terminal 且 review verdict=pass**：t1 pass、t2 completed、t3 completed、t4 completed、t5 verdict=pass（team.json 只读核对）。
- [x] **列明未验证项与残余风险**：见「Tests run → 未验证项」「残余风险」。

需求侧验收（t4/t5 结论）：

- [x] R-01~R-15：15/15 PASS（review.md §3）
- [x] AC-01~AC-14：14/14 PASS（review.md §4）；t4 自写断言 27/27
- [x] DATA 56→124、逐页 [15,9,16,30,24,4,10,16]、68 新键=§3.1 台账（缺0/多0）、旧 56 metadata 不变
- [x] INVENTORY=LISTING 16=16；WFS 4 未动；`QUERIES` 无 `SELECT *`、无新 join、无迁移；未知字段仍被拒
- [x] 测试：pytest 13 passed / 2 skipped、ruff 通过、vitest 4 passed (4)、npm run build exit 0
- [x] t5 findings：0 blocker/high；3 low 非阻断（F-01/F-02/F-03）

## Next step

1. **提交/评审流**：captain / 负责人确认后，只把本交付 13 个文件放同一分支/PR（`git add` 逐文件；勿混入 24 条既有未提交改动），走项目 PR 与 scope gate；未经授权不 push main/dev、不部署。
2. **补验证（有环境时）**：在 `APP_ENV=test` + `TEST_DATABASE_URL` 的隔离 PG 环境复跑 2 个 SKIPPED 用例（`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`）；随后可做真实 `GET /api/business-rules/notification-studio` 回放与（如需要）Playwright E2E。
3. **后续需求**：`warehouse_wfs_fee_alert` 另立《WFS 费用异常通知数据源决策》（D-01，本轮 0 新增、标待重审）；跨界面告警按 t2 方案待负责人回答 Q-01..Q-10 后再走数据源决策门 / PRP，本轮不改代码；文本/日期条件类型另立需求。
4. **文档勘误**：下一轮把 t1 §3.1 M-INV-10 `review_count` 的「建议运算符 小于」改「大于」（F-01，按 R-04/R-08 判符合，不影响本轮）。
5. 状态：本轮到此可交付；不要把 sample/initial 当业务阈值上线。

---
文档编号 NSC-FC-HANDOFF-001 · 团队 notification-studio-field-coverage · 2026-12-24
