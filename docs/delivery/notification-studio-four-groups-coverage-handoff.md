# 通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖 最终集成与交付交接（CODEX_HANDOFF）

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FG-HANDOFF-001 |
| 任务 | t6 — 产品/销售/广告/仓库 菜单数据源：最终集成与交付（文档 + 验收清单） |
| 团队 | notification-studio-menu-coverage-four-groups |
| 作者 | integrator（集成与交付） |
| 日期 | 2026-12-24 |
| 基线 | git HEAD 232f970c（工作区含 t1~t9 未提交交付） |
| 状态 | 最终集成完成；t8 复审 verdict=pass；t9 现字节复验 PASS；可交付 |

本文件是「设置 → 业务配置 → 通知规则」（通知规则中心 V2）产品 / 销售 / 广告 / 仓库 四组菜单数据源覆盖交付的最终交接。
起点：导航 14 组 115 页，通知规则只接入 8 页；四组 36 页（产品 9、销售 7、广告 11、仓库 9）中仅 6 页有数据源、30 页未接入。
本轮完成 36 页全量可接入性审计 → 数据源决策 → 按可接入 4 页补数据源 / 测试 / 文档 → 独立验证 → 质量评审（round 1 发现 1 个 blocker，修复后 round 2 pass）→ 当前字节复验 → 最终集成。

**一句话结论**：36 页 = 已覆盖 6 + 可接入 4 + 需数据源决策 5 + 不适用 21；本轮只把 4 个可接入候选页登记为通知规则数据源，`DATA` 8→12 页、124→159 字段（+35）；0 新表 0 迁移；5 个需数据源决策页与 21 个 ComingSoon 占位页未写 DATA、未编造字段。

## Done

- **t1 全量可接入性审计（只读）**：36 页逐页台账（产品 9 / 销售 7 / 广告 11 / 仓库 9）→ **已覆盖 6、可接入 4、需数据源决策 5、不适用 21**（不适用全部是 ComingSoon 占位）；
  §3 逐页证据 + 建议字段 35 个（6+2+13+14）；§4 需决策 5 页；§5 不适用 21 页；§7 R-01…R-18 + AC-01…AC-13；§8 白名单边界。
- **t2 接口数据源决策与接入规范**：4 个可接入候选页 35 个候选字段逐页给 数据源 / 粒度唯一键 / 时间语义 / 字段目录 / scope / 权限 / 缺失语义 / 同源；
  5 个需数据源决策页 D-01…D-05（未定稿）；21 个不适用页 N-01…N-21 排除依据；§5 接入规范（复用 DATA/QUERIES/SCOPES/TITLES + evaluate/collect，0 新表 0 迁移）。
  文档状态＝**草案 · 待负责人确认**、接口总体状态＝**BLOCKED_BY_OWNER_DECISION**（不冒称已批准）。
- **t3 实现**：按 t1 §3 / t2 §3 的可接入 4 页，在 `studio_sources.DATA` / `QUERIES` / `SCOPES` 与 `studio_runtime.TITLES` 追加
  `ads_sem_campaigns` 6、`sales_review_accelerator` 2、`products_new_product_analysis` 13、`products_launch_tracking` 14 共 35 字段；
  DATA 8→12 页、124→159 字段；TITLES 同序 12；SCOPES 同 4 条；测试 / 文档 / 实现报告同步。
- **t4 独立验证（round 1）**：独立复跑 5 条命令 exit 0，106 条 QA 断言 0 FAIL，AC-01…AC-13 26 条检查 0 FAIL；
  但漏检 F-01（后由 t5 指出，t7 在 verification §8 更正）。
- **t5 质量评审（round 1）**：**verdict=needs_revision** — F-01（blocker）：`QUERIES["products_launch_tracking"]` 的 SELECT 投影引用不存在的
  `t.data_coverage_json`（`NewProductTrackingCurrent` 没有该列，PostgreSQL 会报 column does not exist）；F-02（medium）：t4 漏检该缺陷。
- **t7 修复（round 2）**：从 `QUERIES["products_launch_tracking"]` 删除 `t.data_coverage_json`（保留 `t.data_status`）；新增无 DB 静态断言
  `query_column_reference_issues()` → `{}`，4 条新 QUERY 的 alias.column 全量 81 引用 0 缺失（修复前 82/1）；更新 verification §8。
- **t8 复审（round 2）**：**verdict=pass** — F-01 / F-02 均 resolved，无新 findings，9/9 snapshot 全等。
- **t9 现字节复验（round 2）**：**PASS**（NSC-FG-VER-002）— 对 t7 后当前字节；F-01 已修、81 refs 0 missing、5 条命令 exit 0、12 页 159 字段未回退。
- **t6 最终集成（本任务）**：核对最终 diff 边界（14 个交付文件均在各任务 inScope 内、old-system 零修改、无迁移、无密钥、无越界）；
  只读确认 3 份对外文档的四组菜单数据源说明已由 t3 补齐（无缺口、本轮未改）；新增本交接（NSC-FG-HANDOFF-001）。

### t1~t9 结论与证据汇总

| 任务 | kind | 状态 / 结论 | 核心证据 | 交付文档 |
|---|---|---|---|---|
| t1 | requirements | completed，verdict=pass | 36 页台账 6 已覆盖 / 4 可接入 / 5 需决策 / 21 不适用；§3 可接入 4 页 35 建议字段；R-01…R-18、AC-01…AC-13；§8 白名单 | requirements.md（561 行 / 82,577 B） |
| t2 | work | completed | 4 页候选 35 字段逐页决策；D-01…D-05 阻塞；N-01…N-21 排除；§5 接入规范；0 新表 0 迁移；草案·待负责人确认 | four-groups-decision.md（521 行 / 71,730 B） |
| t3 | implementation | completed | DATA 8→12、124→159、+35（6/2/13/14）；TITLES/SCOPES；pytest 18 passed 2 skipped、ruff、vitest 8、build ✓1.34s | implementation.md（160 行 / 18,741 B） |
| t4 | verification | completed（round 1 PASS，后按 §8 更正；被 t8/t9 取代） | 106 条 QA 断言 0 FAIL + AC 26 条 0 FAIL；漏检 F-01 | verification.md（284 行 / 27,973 B，t7 更新后） |
| t5 | review | failed，verdict=needs_revision | F-01 blocker（t.data_coverage_json 不存在）；F-02 medium（t4 漏检） | review.md §1–§5（223 行含 §6） |
| t7 | repair | completed | 删 t.data_coverage_json 保留 t.data_status；query_column_reference_issues()=={}；81 refs 0 missing；5 命令 exit 0 | studio_sources.py + verification.md §8 |
| t8 | review | completed，verdict=pass | F-01/F-02 resolved；9/9 snapshot 全等；无新 findings | review.md §6 |
| t9 | verification | completed，PASS | NSC-FG-VER-002：F-01 已修；81 refs 0 missing；5 命令 exit 0；12 页 159 字段未回退 | verification-r2.md（162 行 / 16,533 B） |
| t6 | integration | 本任务（提交 completed） | 边界审计 + 文档确认 + 本交接 | handoff.md（本文件） |

### 质量门状态（t6 读 `.agent-teams/notification-studio-menu-coverage-four-groups/team.json`，只读）

| 任务 | 状态 | verdict |
|---|---|---:|
| t1 | completed | pass |
| t2 | completed | — |
| t3 | completed | — |
| t4 | completed | —（round 1 PASS 后被 §8 更正；由 t8/t9 绑定当前字节） |
| t5 | failed | needs_revision（round 1 历史） |
| t7 | completed | — |
| t8 | completed | pass |
| t9 | completed | —（verification，PASS） |
| t6 | 本任务，提交 completed | — |

- 质量门：全部任务 terminal，最新 review verdict = pass（t8，round 2），t9 现字节复验 PASS → 可交付。
- gate warnings（非阻断，t6 读 team.json 原文）：
  - `t1 (requirements) predates content-bound verdicts and recorded no artifact identity` —— captain 已在 t1 supplemental observation 记录交付物
    SHA-256 `29F0734453234EB2655A5A074072015A9DE7170EE22560380E7EC7C42AE01104` / 82,577 B / mtime 10:41:14；t6 重算一致（当前文件同 SHA），内容未改。
  - `t4 (verification) verdict covers a revision that no longer exists`（studio_sources.py e6b820…→188908…）—— 已由 t8 复审 pass 覆盖当前字节、
    t9 现字节复验 PASS 复验；t4 的旧 verdict 不再作为当前证据。
- t5 的 failed / needs_revision 是 round 1 历史记录（F-01/F-02 已由 t7 修复、t8 resolved），不代表最终 verdict。

### 交付级关键数字（t4 / t8 / t9 独立复算一致；t6 只读 import 复核同）

| page_key | 页面 | 字段数 | SCOPES | 来源表（过滤） |
|---|---|---:|---|---|
| `ads_sem_campaigns` | SEM 广告活动 | 6 | `["store"]` | `ods_walmart_sem_performance_daily`（`missing_since IS NULL`） |
| `sales_review_accelerator` | 评价加速器 | 2 | `["store"]` | `ods_walmart_review_accelerator_snapshots`（`date_range='7DAYS'`） |
| `products_new_product_analysis` | 新品表现 | 13 | `["store","sku"]` | `biz_new_product_performance_current` JOIN `biz_new_product_registry` |
| `products_launch_tracking` | 打品跟踪 | 14 | `["store","sku"]` | `biz_new_product_tracking_current` JOIN `biz_new_product_registry` |

- `len(DATA)` 8→12、字段 124→159（+35）；逐页字段数 `[15,9,16,30,24,4,10,16,6,2,13,14]`；`QUERIES` / `SCOPES` / `TITLES` 均 12、set 相等。
- 新增 4 页 6/2/13/14=35 与 t1 §3.1–§3.4 白名单逐键同序、label/unit/choices 全等；`TITLES` 新增：SEM 广告活动 / 评价加速器 / 新品表现 / 打品跟踪。
- 35 字段均为来源表既有列或同表同列算式（33 直接列 + 2 派生：`ctr=round(100.0*clicks/nullif(impressions,0),2)`、`roas=round(sales/nullif(ad_spend,0),2)`）。
- 26 个排除页（5 需决策 + 21 不适用）不在 `DATA`/`QUERIES`/`SCOPES`/`TITLES`；无编造字段。
- `query_column_reference_issues() == {}`：4 条新 QUERY 的 alias.column 引用 81 个（16/13/26/26）0 缺失（修复前 82/1 → 该页 27/1）。
- AC-01…AC-13 独立重算 26 条 0 FAIL；round 1 的 106 条 QA 断言重跑 0 FAIL。
- 0 新表 / 0 新列 / 0 新索引 / 0 Alembic 迁移 / 0 新 API / 0 新权限点。
- 终态测试：pytest 18 passed, 2 skipped；ruff check `All checks passed!`；ruff format --check `14 files already formatted`；vitest 8 passed (8)；npm run build 成功。

## Files changed

### t6 本轮（inScope；1 个新增，0 个修改）

| 文件 | 动作 | 说明 |
|---|---|---|
| `docs/delivery/notification-studio-four-groups-coverage-handoff.md` | 新增 | 本交接文档（NSC-FG-HANDOFF-001） |

`docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html` 三份 inScope 文档：
**t6 只读确认，未改**（t3 已写入四组说明，且 t9 verdictStartSnapshot 已绑定当前字节；改任何字节都会让绑定失效）。确认结果见下表。

### 三份对外文档的四组菜单数据源说明（t6 只读确认，未改）

| 文档 | 位置 | 已含内容（确认） |
|---|---|---|
| `docs/api/notification-studio.md` | `## 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖（2026-12-24）` L51–64；L13 同日段 | 4 页字段表（page_key / 页面 / 字段数 / 字段键 / 来源表 / SCOPES）；ctr/roas 同表算式；store_name / local_sku 来源；choices；sample 非阈值；5+21 未接；0 新表 0 迁移；写明字段不前端硬编码、来自 DATA |
| `docs/data-sources/decisions/notification-studio.md` | `## 2026-12-24 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖` L25–31 | 4 页 35 字段（含字段键）、来源表与过滤、SCOPES；状态=草案（未冒称已批准）；5 需决策 + 21 不适用未写；无新表 / 列 / 索引 / 迁移 / 新 API / 新权限点 |
| `frontend/public/help/notification-studio.html` | L5 条件字段段；L9「业务数据源」段 | 新增 SEM 广告活动、评价加速器、新品表现、打品跟踪 4 个数据源页面；「业务数据源」由导航 + 后台 pages 自动匹配，字段与示例值以后台返回为准 |

### 整条交付链（t1~t9 + t6）文件清单（14 个 = 6 个 tracked 修改 + 8 个新增）

| # | 任务 | 文件 | 类型 | 行数 / 字节 | SHA256 |
|---:|---|---|---|---:|---|
| 1 | t1 | `docs/delivery/notification-studio-four-groups-coverage-requirements.md` | 新增 | 561 / 82577 | `29f0734453234eb2655a5a074072015a9de7170ee22560380e7ec7c42ae01104` |
| 2 | t2 | `docs/data-sources/decisions/notification-studio-four-groups-decision.md` | 新增 | 521 / 71730 | `c4e2d4b975a98890bae6291ccb1890213562c467be1c722893514a8401aa91f8` |
| 3 | t3+t7 | `backend/app/modules/notification_rules/studio_sources.py` | 修改 | 588 / 29628 | `1889089661613db3a84a01e218b2377efe3fcc1be0c3fd7e0d9949ab057f91f1` |
| 4 | t3 | `backend/app/modules/notification_rules/studio_runtime.py` | 修改 | 585 / 21939 | `00454bfb51be76f7a5111fd72771b1c07bc6f98067b31b2949de92e172758de7` |
| 5 | t3 | `backend/tests/modules/notification_rules/test_studio.py` | 修改 | 1274 / 56216 | `c78cc0177c5ce079c0ef9d204edf29cd31ba79577fabe14537ca432a840c07e9` |
| 6 | t3 | `frontend/src/pages/settings/NotificationStudio.test.tsx` | 新增 | 168 / 6289 | `c10f378d46a01054e390ba7458af657b3361bc28f8111d89b62c1193a74e6462` |
| 7 | t3 | `docs/api/notification-studio.md` | 修改 | 64 / 12496 | `8bf6cebf9015ab17f45d1ccd91b54d1605921e71864340c6180b22f1b0d6c69a` |
| 8 | t3 | `docs/data-sources/decisions/notification-studio.md` | 修改 | 31 / 9255 | `9e6400e9834773035f70d6561b3f77ce42810443d2719d1fe3e3675c4d7c901b` |
| 9 | t3 | `frontend/public/help/notification-studio.html` | 修改 | 12 / 3867 | `b190a262334552da9188228c0ce3151ac6c9472ef84365ffa1fd93ebe871fc57` |
| 10 | t3 | `docs/delivery/notification-studio-four-groups-coverage-implementation.md` | 新增 | 160 / 18741 | `674044655114f386292839593e1731d5b62262c3b5579c49c287f6adef8c9ac5` |
| 11 | t4+t7 | `docs/delivery/notification-studio-four-groups-coverage-verification.md` | 新增 | 284 / 27973 | `cc351dcf2bb969989d81863ab6602bdeab0d0dce338491e1138632cdaf75f9e9` |
| 12 | t5+t8 | `docs/delivery/notification-studio-four-groups-coverage-review.md` | 新增 | 223 / 20655 | `50a596dafb1c7ca0f6d69b361cc0a545d1e423d75dd6929c170410bc3ba9601f` |
| 13 | t9 | `docs/delivery/notification-studio-four-groups-coverage-verification-r2.md` | 新增 | 162 / 16533 | `d0dba92cab5e8a2dce13f731659a8e2c1986a47a65e6903fd1936160d1e6f293` |
| 14 | t6 | `docs/delivery/notification-studio-four-groups-coverage-handoff.md` | 新增 | 本文件 | —（自指不列） |

### 整体 diff 与边界审计（t6 实测）

| 检查项 | 结果 |
|---|---|
| t6 自身改动 | 只新增 `docs/delivery/notification-studio-four-groups-coverage-handoff.md`（inScope）；3 份对外文档只读确认，未改；未改 backend / frontend/src / old-system |
| t1~t9 归属文件 | 13 个，全部落在对应任务 inScope 内（t3 的 8 个 ⊆ t1 §8.2 白名单；t4/t7 的 verification 同一文件；t5/t8 的 review 同一文件；t9 的 verification-r2）；无白名单外文件 |
| old-system 零修改 | `git diff --name-only -- old-system` 空；`git status --short -- old-system` 空；old-system 最新 mtime 2026-12-16 15:47:15 |
| 无 alembic 迁移 | `git diff --name-only -- backend/alembic` 空；`git status --short -- backend/alembic` 空；versions 150 个文件，最新 mtime 2026-12-22 19:52:34，无本轮新增 |
| 无密钥 | 交付 tracked diff 新增行 secret 正则 0 命中；`git status --short -- '.env*'` 空；无 .env 文件 |
| 无越界 | 团队启动（2026-12-24 10:27:20）后新增 / 修改的 `git status` 条目 = 本交付 14 条（写本文件前 13 条），无其它；无 out-of-scope 文件 |
| 归属方法 | mtime ≥ 10:27:20 归为本交付；`git status --porcelain=v1 -uall` 写前 51 条 = 本交付 13 + 既有 38；写后 52 条 = 本交付 14 + 既有 38 |
| 既有无关改动（不得混入） | 团队启动前已改：`.gitignore` 12-21 14:45:24、`backend/app/main.py` 12-21 14:47:22、`docs/business-rules/navigation-spec.md` 12-23 20:07:37、`frontend/src/config/navigation.ts` 12-23 19:55:52、`frontend/src/layouts/components/secondaryMenuItems.test.tsx` 12-23 19:56:00、`frontend/src/pages/settings/NotificationPilotPanel.tsx` 09:44:59、`frontend/src/pages/settings/NotificationStudio.tsx` 09:44:59 等，共 38 条 —— 非本交付，未触碰，未计入 |
| 快照一致（t9） | t9 reviewedArtifacts 9 项，t6 复跑前后逐项 SHA256+size 全等（9/9）；t6 只新增 handoff，未改任何已绑定文件 |
| 空白检查 | `git diff --check` exit 0（无输出） |

## Commands run

t6 集成审计（工作目录 `<repo-root>`，2026-12-24 11:12–11:20）：

| # | 命令 | exit | 结果 |
|---:|---|---:|---|
| 1 | `git status --porcelain=v1 -uall` + Python 按 mtime≥10:27:20 归类（`%TEMP%\t6_classify.py`） | 0 | 写前 51 条 = 本交付 13 + 既有 38；写后 52 条 = 本交付 14 + 既有 38 |
| 2 | `git diff --name-only -- old-system`；`git status --short -- old-system` | 0 | 均空 → old-system 零修改；old-system 最新 mtime 2026-12-16 15:47:15 |
| 3 | `git diff --name-only -- backend/alembic`；`git status --short -- backend/alembic` | 0 | 均空；versions 150 个，最新 2026-12-22 19:52:34 → 无本轮迁移 |
| 4 | `git status --short -- '.env*'` | 0 | 空；无 .env 文件 |
| 5 | 交付 diff 新增行 + 新文档 secret 正则扫描（api_key/secret/password/token/sk-/PRIVATE KEY） | 0 | 新增行 0 命中（文档正文 3 处 "token" 是代码词非密钥） |
| 6 | Python sha256/size/mtime：13 个交付文件 → 对 t8/t9 reviewedArtifacts | 0 | 9/9 全等（`studio_sources.py` 188908…29628 等） |
| 7 | Python 只读 import：len(DATA)=12 / sum=159 / 逐页计数 / TITLES / SCOPES / query_column_reference_issues()=={} / tracking data_coverage_json=False、data_status=True | 0 | 全同 t9 §4 |
| 8 | `git diff --check` | 0 | 无输出 |

复跑（t6 在集成后重跑，与 t4/t8/t9 一致）：

| # | 命令 | exit | 结果 |
|---:|---|---:|---|
| 9 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `18 passed, 2 skipped in 0.96s` |
| 10 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` |
| 11 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` |
| 12 | `cd frontend && cmd /c "npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx src/pages/settings/safeUuid.test.ts"` | 0 | `Test Files 2 passed (2)` / `Tests 8 passed (8)`，Duration 6.59s |
| 13 | `cd frontend && cmd /c "npm.cmd run build"` | 0 | `tsc -b && vite build`；11246 modules transformed；`✓ built in 1.22s`；仅既有 chunk-size warning |
| 14 | 复跑后 sha256 复核 t9 reviewedArtifacts 9 项 | 0 | 9/9 全等（未漂移） |

> 备注：Windows 下 `npx.ps1`/`npm.ps1` 被 ExecutionPolicy 阻止，用等价的 `npx.cmd`/`npm.cmd`（`cmd /c` 取真实 exit code，同 t4/t8/t9）。

## Tests run

| 测试 / 检查 | 本轮（t6）结果 | 来源 |
|---|---|---|
| backend `test_studio.py` | **18 passed, 2 skipped**，exit 0（0.96s；20 collected） | t4/t7/t8/t9 同：18/2 |
| backend ruff check / format --check | exit 0 / exit 0（14 files already formatted） | 同 t4/t8/t9 |
| frontend `NotificationStudio.test.tsx` + `safeUuid.test.ts` | **2 files passed (2)，8 passed (8)** | 同 t4/t8/t9 |
| frontend `npm run build` | exit 0（11246 modules，✓ 1.22s） | 同 t4/t8/t9 |
| t4 独立断言 | 106 条 QA 断言 0 FAIL；AC-01…AC-13 26 条检查 0 FAIL | verification.md §4 / t9 §4 |
| t8 独立复核 | 81 alias.column refs 0 missing；9/9 snapshot 全等；AC 26 条 0 FAIL | review.md §6 |
| t9 独立复核 | 26 条检查 0 FAIL；负控 caught；12 页 / 159 字段未回退 | verification-r2.md §2–§4 |
| t6 只读 import | len(DATA)=12、159、计数 `[15,9,16,30,24,4,10,16,6,2,13,14]`、query_column_reference_issues()=={} | 本文件 § Done 关键数字 |

**未验证项（不得当作已验）**：

- **2 个 PostgreSQL 用例 SKIPPED**：`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`（需 `APP_ENV=test` + `TEST_DATABASE_URL`，`_pg_support.py:26` 基线逻辑）。
  → 4 条新 QUERY **未在真实 PostgreSQL 执行**；本轮补的 alias.column→model columns 全量静态断言只证明「列存在」，不证明 SQL 语法 / 类型 / 函数在 PG 可执行。
  这是本轮最大残余未验证项（F-01 当时的盲区）。有 PG 环境时请复跑这 2 个用例。
- **无真实 HTTP / 无 DB 实测 / 无浏览器 E2E**：未调 `GET /api/business-rules/notification-studio` 实发 HTTP；未连数据库 / 生产；未跑浏览器。
- **D-06 只读库前提未确认**：`NEW_PRODUCTS_READ_DATABASE_URL` 若生产单独配独立只读连接、`studio_runtime.collect` 用主 session，能否读 `biz_new_product_*_current` 属环境 / 负责人确认（t1 §9.1 D-06 / t2 §5.6 E-01）。
- **未做真实 collect 执行**：只做模块 import / 静态 SQL 文本与 metadata 检查，未跑 `scoped_source` / `collect` 实际查询。
- **未全量跑其它测试目录**、未逐字审全文语义（承 t4 §6.1）。
- **非阻断观察**：`query_column_reference_issues()` 对未知 alias 静默忽略（t9 §2.2；本轮 0 未知 alias，不影响 PASS）。

**残余风险 / 注意（不改变 verdict）**：

- `sample` / `initial` / `op` 是 UI 演示合成值，不是业务阈值；使用方不应依赖。
- 5 个需数据源决策页（D-01…D-05）本轮未做；21 个 ComingSoon 占位页不适用；不得为它们编字段。
- 上一轮 field-coverage 等 38 条既有未提交改动不属本交付；提交时只应 add 本交付 14 个文件，勿混入。
- 工作区无权限模型改动、无数据库迁移、无外部调用、无生产部署。
- gate warnings（t1 identity / t4 旧字节）见上「质量门状态」，均非阻断，已说明。

## Context / docs checked

- `docs/delivery/notification-studio-four-groups-coverage-requirements.md`（t1，NSC-FG-REQ-001，561 行）：§1.2 总览、§3.1–3.4 可接入 4 页字段台账、§4 需决策 5 页、§5 不适用 21 页、§7 R-01…R-18 / AC-01…AC-13、§8 白名单
- `docs/data-sources/decisions/notification-studio-four-groups-decision.md`（t2，NSC-FG-DEC-001，521 行）
- `docs/delivery/notification-studio-four-groups-coverage-implementation.md`（t3，NSC-FG-IMPL-001，160 行）
- `docs/delivery/notification-studio-four-groups-coverage-verification.md`（t4/t7，NSC-FG-VER-001，284 行）
- `docs/delivery/notification-studio-four-groups-coverage-review.md`（t5/t8，NSC-FG-REV-001，223 行）
- `docs/delivery/notification-studio-four-groups-coverage-verification-r2.md`（t9，NSC-FG-VER-002，162 行）
- 三份对外文档全文与 diff：`docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`
- `AGENTS.md` §4 边界、§17 完成报告格式（本文件按此格式）
- `.agent-teams/notification-studio-menu-coverage-four-groups/team.json`（只读诊断：任务状态、reviewedArtifacts/sha256）
- 基线 git HEAD `232f970c`；工作区 mtime 归因（团队创建 2026-12-24 10:27:20）
- 未使用外部 Skill / Context7

## Risk check

- 是否修改 `old-system/`：**否**（`git diff --name-only -- old-system` 空、`git status --short -- old-system` 空）
- 是否连接数据库：**否**（只跑单元测试；2 个 PG 用例 SKIPPED）
- 是否修改 `.env` / 密钥：**否**（`.env*` 无改动；交付 diff 新增行 secret 扫描 0 命中）
- 是否调用外部 API：**否**
- 是否影响权限：**否**（未改权限模型 / 未新增权限点）
- 是否影响数据库迁移：**否**（无 alembic 改动 / 新文件；无新表新列新索引）
- 是否使用外部 Skill：**否**
- 是否做生产部署：**否**
- 是否越界：**否**（t6 只新增 1 个 inScope 文件；t1~t9 归属 13 文件均在各任务 inScope 内，t3 的 8 个 ⊆ t1 §8.2 白名单）
- 回归：既有 8 页 124 字段 / 顺序未变；`studio_api.py`、`evaluate` / `OPS` / `Condition` 类型、返回协议未改。
- 遗留：见上「未验证项」「残余风险」（PG 未实测、无真实 HTTP/E2E、D-06 未确认等）。

## Acceptance checklist

t6 合同验收：

- [x] **核对最终 diff 只含 inScope 文件**：t6 只新增 `docs/delivery/notification-studio-four-groups-coverage-handoff.md`（inScope）；t1~t9 归属 13 文件均在各任务 inScope 内（t3 的 8 个 ⊆ t1 §8.2 白名单）；无越界；无 out-of-scope 文件。
- [x] **old-system 零修改、无迁移、无密钥**：三条命令均空 / 0 命中（见「整体 diff 与边界审计」）。
- [x] **确认 / 补齐三份对外文档的四组菜单数据源说明**：`docs/api/notification-studio.md` §L51–64、`docs/data-sources/decisions/notification-studio.md` L25–31、`frontend/public/help/notification-studio.html` L5/L9 均已含四组说明（t6 只读确认，无缺口，未改）。
- [x] **交付 handoff**：本文件含 Done / Files changed / Commands run / Tests run / Context / Risk check / Acceptance checklist / Next step。
- [x] **汇总全部证据与未验证项**：见上各节；未验证项（2 个 PG 用例 SKIPPED、无真实 HTTP / DB / E2E、D-06）已列。
- [x] **全部质量任务 terminal 且 review verdict=pass**：t8 verdict=pass；t9 现字节复验 PASS；t5 的 needs_revision 已被 t7→t8 修复复审取代。

需求侧验收（t8/t9 结论）：

- [x] R-13 / R-14 / R-15 / R-16 / R-17 PASS（review.md §6）
- [x] AC-01…AC-13：26 条检查 0 FAIL
- [x] DATA 8→12 页、124→159 字段，逐页 `[15,9,16,30,24,4,10,16,6,2,13,14]`；35 新字段 = t1 §3 白名单
- [x] 26 排除页未硬接；0 新表 / 0 迁移；`query_column_reference_issues()=={}`（81 refs 0 missing）
- [x] 测试：pytest 18 passed / 2 skipped、ruff 通过、vitest 8 passed (8)、npm run build exit 0
- [x] findings：F-01 / F-02 resolved，无新 findings

## Next step

1. **提交 / 评审流**：captain / 负责人确认后，只把本交付 14 个文件放同一分支 / PR（`git add` 逐文件；勿混入 38 条既有未提交改动），走项目 PR 与 scope gate；未经授权不 push main/dev、不部署。
2. **补验证（有环境时）**：在 `APP_ENV=test` + `TEST_DATABASE_URL` 的隔离 PG 环境复跑 2 个 SKIPPED 用例（`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`）；随后可做真实 `GET /api/business-rules/notification-studio` 回放与（如需要）Playwright E2E。
3. **后续需求**：5 个需数据源决策页（D-01…D-05）另立数据源决策，本轮未做、未硬接；D-06 只读库前提请负责人确认；未把 sample / initial 当业务阈值上线。
4. 状态：本轮到此可交付；t9 现字节复验 PASS 绑定当前 9 个 artifact，本交接只新增不修改已绑定文件。

---

文档编号 NSC-FG-HANDOFF-001 · 团队 notification-studio-menu-coverage-four-groups · 2026-12-24
