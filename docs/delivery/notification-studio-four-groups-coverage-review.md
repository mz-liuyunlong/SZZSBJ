# 通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖 质量评审

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FG-REV-001 |
| 任务 | t5 — 产品/销售/广告/仓库 菜单数据源：质量评审（round 1） |
| 团队 | notification-studio-menu-coverage-four-groups |
| 作者 | reviewer（质量评审） |
| 日期 | 2026-12-24 |
| 评审对象 | t3 实现 `docs/delivery/notification-studio-four-groups-coverage-implementation.md`（NSC-FG-IMPL-001）+ t4 独立验证 `docs/delivery/notification-studio-four-groups-coverage-verification.md`（NSC-FG-VER-001） |
| 对照基线 | t1 需求 `docs/delivery/notification-studio-four-groups-coverage-requirements.md`（NSC-FG-REQ-001，82577 bytes，SHA256 `29F0734453234EB2655A5A074072015A9DE7170EE22560380E7EC7C42AE01104`）；t2 决策 `docs/data-sources/decisions/notification-studio-four-groups-decision.md`（NSC-FG-DEC-001，71730 bytes，SHA256 `C4E2D4B975A98890BAE6291CCB1890213562C467BE1C722893514A8401AA91F8`） |
| 评审结论 | round 1：**NEEDS_REVISION（verdict=needs_revision）** — 发现 1 个 blocker 级实现缺陷（F-01）：`products_launch_tracking` 的 QUERY 引用不存在的模型列 `t.data_coverage_json`，该页 SQL 在 PostgreSQL 必报错。→ **round 2（t8，t7 修复后）：PASS（verdict=pass）**，见文末 §6。 |

## 0. 结论摘要

- **verdict = needs_revision**。t3 的 4 页 35 字段追加在计数、顺序、label/unit/choices、SCOPES、TITLES、AC-01…AC-13 上与 t1 §3 白名单一致，
  4 条 verify 命令也复跑通过；但 **t3 的 `QUERIES["products_launch_tracking"]` SELECT 投影第 416 行引用了 `t.data_coverage_json`，
  而 `NewProductTrackingCurrent` 模型没有这个列**（建表迁移也没有）→ PostgreSQL 执行会报
  `column t.data_coverage_json does not exist`，`products_launch_tracking` 的 `collect` 会直接报错，该页数据源不可用。
  这是 1 个 blocker（F-01），故不能判 pass。
- **F-01 没被 t3 的 18 passed / t4 的 106 条 QA 断言拦住**：t3 的 `test_four_group_new_pages_query_projections` 只做
  `field_key in sql` 的子串检查；两个 PostgreSQL 用例（`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`）
  因无 `APP_ENV=test` + `TEST_DATABASE_URL` 被 SKIPPED；t4 §3.3 的「无来源字段 0」只核了 33 个 **DATA 字段**的来源列，
  没有核 QUERY 里所有 `alias.column` 引用。t4 漏检此缺陷（F-02，medium）。
- **本轮 reviewer 独立复跑（亲自执行）**：`pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider`
  → **18 passed, 2 skipped in 1.11s**（20 tests collected），exit 0；`ruff check` → `All checks passed!`；
  `ruff format --check` → `14 files already formatted`；`vitest run` → **2 files passed (2), Tests 8 passed (8)**；
  `npm run build` → `✓ built in 1.38s`，exit 0。
- **独立静态核对（自写只读脚本）**：`DATA` 8→12 页、124→159 字段（逐页 `[15,9,16,30,24,4,10,16,6,2,13,14]`），
  新增 4 页 35 字段与 t1 §3.1–§3.4 的台账逐键同序、label/unit 全等；`TITLES` 12 同序；`SCOPES` 与 t2 §2.1 一致；
  26 个排除页均不在 `DATA`/`QUERIES`/`SCOPES`；AC-01…AC-13 自写 26 条检查 0 FAIL；
  **但全量扫描 4 条新 QUERY 的 `alias.column` 引用对模型列时，`products_launch_tracking` 命中 1 个缺失列（即 F-01）**。
- **范围合规**：本评审只新增 `docs/delivery/notification-studio-four-groups-coverage-review.md`；未修改任何实现文件；
  8 个 t3 产物在评审开始（t5 `verdictStartSnapshot`）与评审结束的 SHA256 完全一致。

## 1. 评审范围、输入与方法

### 1.1 输入与身份

| 输入 | 行/字节 | SHA256 |
|---|---:|---|
| t1 `docs/delivery/notification-studio-four-groups-coverage-requirements.md` | 561 行 / 82577 | `29F0734453234EB2655A5A074072015A9DE7170EE22560380E7EC7C42AE01104` |
| t2 `docs/data-sources/decisions/notification-studio-four-groups-decision.md` | 521 行 / 71730 | `C4E2D4B975A98890BAE6291CCB1890213562C467BE1C722893514A8401AA91F8` |
| t3 实现报告 `docs/delivery/notification-studio-four-groups-coverage-implementation.md` | 160 行 / 18741 | `674044655114f386292839593e1731d5b62262c3b5579c49c287f6adef8c9ac5` |
| t4 验证报告 `docs/delivery/notification-studio-four-groups-coverage-verification.md` | 226 行 / 22520 | `CC3DEBFADDD38B4BEDA882CA7DCF307A5CA47C61F63619D081C6CC958540CE70` |

`verdictStartSnapshot` 的 8 个 t3 产物（本轮评审前后逐文件重算 SHA256 均相等，未改实现文件）：
`studio_runtime.py` `00454bfb…58de7` 21939；`studio_sources.py` `e6b820fc…4b04b6` 27718；`test_studio.py` `c78cc017…0c07e9` 56216；
`docs/api/notification-studio.md` `8bf6cebf…d6c69a` 12496；`docs/data-sources/decisions/notification-studio.md` `9e6400e9…7c901b` 9255；
`docs/delivery/notification-studio-four-groups-coverage-implementation.md` `67404465…8c9ac5` 18741；
`frontend/public/help/notification-studio.html` `b190a262…1fc57` 3867；
`frontend/src/pages/settings/NotificationStudio.test.tsx` `c10f378d…e46462` 6289。

### 1.2 方法

1. 逐条读 t1（561 行）、t2（521 行）的相关条款，与 t3 代码、t4 报告对照；不照抄 t3/t4 自述。
2. 本轮亲自复跑 t3 verify 的 5 条命令（§2.1），并自写只读脚本重算计数/元数据/AC（§2.2–§2.4）。
3. **全量列引用核对（本轮新增检查，t4 未做）**：对 4 条新 QUERIES 的每一个 `alias.column` 引用，逐项对 SQLAlchemy
   模型 `__table__.columns` 命中检查 → 发现 F-01。
4. 边界：只读复核；只新增本文件；不改 backend/frontend/old-system、不改测试或其它文档。

## 2. 独立复核（本轮实际执行）

### 2.1 本轮 reviewer 独立复跑（亲自执行）

| # | 命令 | exit | 实际输出摘要 | 判定 |
|---|---|---:|---|---:|
| 1 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `.ss................. [100%]` → **18 passed, 2 skipped in 1.11s**；`--collect-only -q` = 20 tests collected | PASS |
| 2 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` | PASS |
| 3 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` | PASS |
| 4 | `cd frontend && node_modules/.bin/vitest.cmd run src/pages/settings/NotificationStudio.test.tsx src/pages/settings/safeUuid.test.ts` | 0 | Test Files 2 passed (2)，**Tests 8 passed (8)**（NotificationStudio 6 + safeUuid 2，Duration 7.46s） | PASS |
| 5 | `cd frontend && npm.cmd run build` | 0 | `tsc -b && vite build`，`✓ built in 1.38s`，仅既有 chunk 体积 warning | PASS |

与 t3/t4 报告的数字一致（18/2、14 files、8/8、build exit 0）。2 个 skipped 仍是
`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`（无 `APP_ENV=test` + `TEST_DATABASE_URL`，`_pg_support.py:26`）。

### 2.2 计数、顺序、元数据（自写只读脚本）

| 检查 | 结果 |
|---|---|
| `len(DATA)==len(QUERIES)==len(SCOPES)==len(TITLES)==12`；四者 set 相等 | ✓ |
| 逐页字段数 `[15,9,16,30,24,4,10,16,6,2,13,14]`，合计 159 = 124 + 35 | ✓ |
| `list(DATA)[:8]` 原序（pmc_purchase_board, data_center_task_center, products_listing_management, sales_daily_sales, sales_order_profit, warehouse_wfs_fee_alert, products_product_management, warehouse_inventory_alert） | ✓ |
| `list(DATA)[8:]` = ads_sem_campaigns, sales_review_accelerator, products_new_product_analysis, products_launch_tracking | ✓ |
| t1 §3.1–§3.4 台账解析：35 个键逐页同序、label/unit 全等（6/2/13/14） | ✓ 35/35 |
| `status` choices（ENROLLED=报名中…）、`final_result` choices（打品成功/打品失败） | ✓ |
| `TITLES` 尾 4：SEM 广告活动 / 评价加速器 / 新品表现 / 打品跟踪；`zip(DATA,TITLES,strict=True)` 等长 | ✓ |
| `SCOPES` 尾 4：`["store"]`, `["store"]`, `["store","sku"]`, `["store","sku"]` | ✓ |
| 26 个排除页（5 需决策 + 21 不适用）不在 DATA/QUERIES/SCOPES；无其它新 key（set(DATA)=原8∪新4） | ✓ |
| 33 个非派生 DATA 字段的来源列命中对应 SQLAlchemy model `__table__.columns`（2 个派生字段 ctr/roas 为同表同列算式） | ✓ |
| **4 条新 QUERY 的 `alias.column` 引用逐项对模型列** | **✗ 1 个缺失：`t.data_coverage_json`（F-01）** |

列引用扫描明细：`ads_sem_campaigns` 16 个引用 0 缺失；`sales_review_accelerator` 13 个 0 缺失；
`products_new_product_analysis` 26 个 0 缺失；`products_launch_tracking` 27 个引用中 1 个缺失（`t.data_coverage_json`）。
4 条 QUERY 的投影列别名无重复、无 `select *`、各 1 个 `:account` 占位；`obj`/`label`/`observed` 齐备。

### 2.3 t1 R-13 / R-14 / R-15 / R-16 / R-17 对照（t3 可执行部分）

| 编号 | 判定 | 评审证据（本轮独立复跑/静态核对） |
|---|:---:|---|
| R-13 DATA 形状 | PASS | §2.2：12 页、159 字段、原 8 页同序、TITLES 12 同序、set 相等 |
| R-14 测试/文档同步 | PASS | §2.1：pytest 18/2、ruff、vitest 8/8、build exit 0；docs/api、docs/data-sources/decisions、help 均有本轮段落，implementation.md 存在 |
| R-15 不越界 | PASS | old-system `git status` 空、alembic 最新 2026-12-22 无新增、无 .env、navigation.ts(12-23)/studio_api.py(12-21) mtime 早于 t3；新增 set = 原 8 ∪ 新 4，无 4/5 页硬接，无编造列 |
| R-16 可复现 AC | PASS | §2.4：AC-01…AC-13 自写复算 26 条 0 FAIL |
| R-17 可追溯 | PASS | t3 implementation.md 引 t1/t2 行号、§1.2 数字与 §3 来源 |
| R-01~R-12、R-18 | N/A | 系 t1 审计文档自身的交付约束（t1 §7 已写明“下一阶段（t3）”的是 R-13~R-15），不是 t3 的义务，不重复评 |

### 2.4 AC-01…AC-13 独立重算

自写（不 import t3 测试函数）调 `Spec.model_validate` → `evaluate`：**26 条检查 0 FAIL**。
AC-01 impressions 1200→True / 800→False / {}→None；AC-05 同（reviews_collected）；AC-06 status ENROLLED→True / EXPIRED→False；
AC-11 final_result 打品成功→True / 打品失败→False；AC-12 `not_a_field` → `ValueError: invalid page field`（Pydantic ValueError）；
AC-13 `{}`→None（→MISSING_FACTS，非 False/0）；AC-02/03/04/07/08/09/10 均 PASS（同 t4 §4）。

### 2.5 t4 验证报告评审

- t4 报告 226 行，含 §2 实跑命令、§3 逐页对照、§4 逐条 AC、§5 R-13/14/15、§6 未验证项。其 5 条命令数字与
  本轮独立复跑一致（18/2、8/8、1.34s→本轮 1.38s 属毫秒级波动）。
- **漏检 F-01**：§3.3「无来源字段 0」只对 33 个 DATA 字段的来源列做模型命中检查（`__table__.columns`），
  没有把 QUERY 里全部 `alias.column` 引用（包括非 DATA 的附加投影列）对模型列核一遍，因此没有发现
  `t.data_coverage_json` 不存在；§6.1 已承认 2 个 PG 用例 SKIPPED，但未把「QUERY 全列名未验证」的后果推出来（应为最高级未验证项）。
  → 记 F-02（medium）。
- t4 其余判定（token `date_range='7DAYS'`、`is_currently_tagged`、`dim_lingxing_stores` 等）本轮抽查一致，无异议。

### 2.6 文档与边界

- docs/api/notification-studio.md 有「产品 / 销售 / 广告 / 仓库 菜单数据源覆盖（2026-12-24）」节（4 页、字段键、来源、SCOPES）；
  docs/data-sources/decisions/notification-studio.md 追加同日四组条；frontend/public/help/notification-studio.html 有 4 页说明。
- 边界：`git status --short -- old-system` 空；`alembic/versions` 最新 mtime 2026-12-22（无本轮新增）；无 .env。
- 只改了 8 个 t3 白名单文件 + t4 的 verification 文档；本轮评审只新增评审文档；8 个产物 SHA256 与 t5 快照全等。

## 3. 结构化 findings

```json
[
  {
    "id": "F-01",
    "severity": "blocker",
    "problem": "QUERIES['products_launch_tracking'] 的 SELECT 投影（studio_sources.py:416）引用 t.data_coverage_json，但 NewProductTrackingCurrent（new_products/models.py:234-298，45 列）没有 data_coverage_json 列（只有 data_status；data_coverage_json 只在 NewProductPerformanceCurrent models.py:227 有）；建表迁移 20261112_0088_new_product_tracking_foundation.py:152-216 的 biz_new_product_tracking_current 也没有该列，全部 alembic 无后续加列。PostgreSQL 执行该 QUERY 会报 column t.data_coverage_json does not exist，products_launch_tracking 的 collect 直接失败、该页数据源不可用。27 个 alias.column 引用逐项对 __table__.columns 仅此 1 缺失；其余 3 条新 QUERY 0 缺失。t3 test_four_group_new_pages_query_projections 只做 field_key in sql 子串检查；2 个 PG 用例被 SKIP，t4 的 106 条断言与 §3.3 '无来源字段 0' 只核 33 个 DATA 字段，未核 QUERY 的全部列引用，漏检。",
    "requiredFix": "从 QUERIES['products_launch_tracking'] 的 SELECT 投影删除 t.data_coverage_json（保留 t.data_status），与 t1 §3.4 的查询所需列一致；新增一个无 DB 的静态断言：对 4 条新 QUERY 的每个 alias.column 引用逐一断言 ∈ 对应 model.__table__.columns 或允许的 pseudo（boundary/scope 列）。改后按 t3 verify 5 条命令复跑；有 PG 环境时复跑 test_actual_model_projections_and_empty_rollback。修复后重新送 reviewer 评审。",
    "file": "backend/app/modules/notification_rules/studio_sources.py",
    "line": 416,
    "resolved": false
  },
  {
    "id": "F-02",
    "severity": "medium",
    "problem": "t4 独立验证报告 §3.3 的「无来源字段 0 / 33 个非派生字段来源列命中模型列」只核了 DATA 字段的来源列（33 条），未把 4 条新 QUERY 的全部 alias.column 引用（含 data_status/data_coverage_json 等附加投影列）逐项对 __table__.columns 检查；§6.1 记了 2 个 PG 用例 SKIPPED 但未推到 QUERY 列名未验证的结论；因而漏检 F-01（t.data_coverage_json 不存在），给出 PASS 结论过宽。",
    "requiredFix": "t3 修复后重新做独立验证：补「4 条 QUERY 的 alias.column 全量对 model columns」检查（或复跑 PG 用例），并把漏检的 F-01 记入复核；更新 verification 结论。",
    "file": "docs/delivery/notification-studio-four-groups-coverage-verification.md",
    "line": 123,
    "resolved": false
  }
]
```

补充（非 finding 观察）：`t3` 的 `products_new_product_analysis` 与 `products_launch_tracking` 额外投影 `p.data_status,p.data_coverage_json`
（前者合法存在；后者缺失 → F-01 的根因是把它复制到 tracking query）；`data_status/data_coverage_json` 不是 DATA 条件字段，不参与条件判断。
`t4 §3.5` 已自述未做旧 8 页 metadata 的逐字节对比（t3 前快照未留存），属残余未验证项，不另记。

## 4. 未验证 / 残余风险（不改变 verdict）

- 2 个 PostgreSQL 用例 SKIPPED（无 `APP_ENV=test` + `TEST_DATABASE_URL`）→ 无法在真 PG 执行 QUERY；F-01 就是该盲区。
  修 F-01 后必须补静态全列核对，有 PG 环境时复跑 `test_actual_model_projections_and_empty_rollback`
  （它用 `model.__table__.columns` 建表后逐条执行 QUERIES，正常会抛 `column t.data_coverage_json does not exist`）。
- 未做真实 HTTP / 浏览器 E2E；未验证 `NEW_PRODUCTS_READ_DATABASE_URL` 独立只读库（D-06，同 t1 §9.1 / t2 §5.7）；
  旧 8 页 metadata 未逐字节对比（计数、顺序、既有用例 PASS 等间接证据一致）。
- D-01…D-05 五页仍未做，未硬接，符合 t1 §4 / t2 §4。

## 5. 本轮评审的验收与合规

- [x] 写了 `docs/delivery/notification-studio-four-groups-coverage-review.md`（本文件），含逐条 R/AC 证据与 verdict。
- [x] 未修改实现文件：t5 `verdictStartSnapshot` 的 8 个 t3 产物 SHA256 评审前后全等；未改 backend/frontend/old-system。
- [x] 未改其它交付文档；未改团队状态文件（只读诊断 + agent_teams_* 工具）。
- [x] `agent_teams_update_task(t5, status=failed, verdict=needs_revision, findings=[F-01,F-02])` 已提交（attempt_id 见任务）。

**round 1 最终结论：verdict = needs_revision（t3 修复 F-01 并重新验证后重审）。**

---

## 6. Round 2 复审（t8，2026-12-24，t7 修复后）

| 项 | 值 |
|---|---|
| 复审任务 | t8 — review-round-2（attempt 1） |
| 复审对象 | t7 修复（attempt 1；changedPaths = `backend/app/modules/notification_rules/studio_sources.py`、`docs/delivery/notification-studio-four-groups-coverage-verification.md`） |
| 复审基线 | t8 `verdictStartSnapshot` 9 个 artifact：`studio_sources.py` `1889089661613db3a84a01e218b2377efe3fcc1be0c3fd7e0d9949ab057f91f1` 29628；`verification.md` `cc351dcf2bb969989d81863ab6602bdeab0d0dce338491e1138632cdaf75f9e9` 27973；其余 7 个与 t5 快照全等 |
| 复审结论 | **PASS（verdict=pass）** — F-01 已修复且独立复验通过；F-02 已随 verification §8 修订；无新 findings |

### 6.1 F-01 修复的独立复验（本轮 t8 亲自执行）

- 修复后 `QUERIES["products_launch_tracking"]` 的 SELECT 投影末段为 `t.return_rate_units_pct,t.final_result,t.data_status`
  （studio_sources.py:416），**已无 `t.data_coverage_json`**；`'data_coverage_json' in QUERIES['products_launch_tracking']` = False；
  `QUERIES["products_new_product_analysis"]` 的合法 `p.data_coverage_json` 保留（studio_sources.py:403）。`t.data_status` 保留。
- 自写独立 regex 全量扫描 4 条新 QUERY 的 `alias.column` → 对应 SQLAlchemy model `__table__.columns`：**81 个引用 0 缺失**
  （ads_sem_campaigns 16、sales_review_accelerator 13、products_new_product_analysis 26、products_launch_tracking 26；修复前 82/1 →
  该页 27/1）。未知 alias 0；alias 绑定 d,s / d,s / r,p / r,t 与模型一致。
- t7 新增的 `query_column_reference_issues()`（studio_sources.py:552-584）实测返回 `{}`；模块级
  `QUERY_COLUMN_ISSUES = query_column_reference_issues(); assert not QUERY_COLUMN_ISSUES`（:587-588）导入通过（无 DB）。
  该断言覆盖 4 条新 QUERY；`__table__.columns` 逐项核对，与 reviewer 自写扫描一致。
- 其余未回退：`len(DATA)=12`、逐页 `[15,9,16,30,24,4,10,16,6,2,13,14]` 合计 159；t1 §3 台账解析 35 键逐页同序 label/unit 全等；
  TITLES/SCOPES 同前；AC-01…AC-13 独立重算 26 条 0 FAIL（自写脚本）。
- 5 条 verify 命令（t8 复跑）：pytest **18 passed, 2 skipped in 1.07s** exit 0；ruff check `All checks passed!`；
  ruff format `14 files already formatted`；vitest `2 files passed (2), Tests 8 passed (8)`；build `✓ built in 1.31s` 均 exit 0。
- 快照：本轮全部命令后 9 个 artifact SHA256 与 t8 `verdictStartSnapshot` 全等。与 t5 快照相比**只变 2 个文件**
  （studio_sources.py、verification.md），与 t7 changedPaths 完全一致；其余 7 个未改（未回退/未扩面）。
- 边界：`old-system` 未改；无迁移、无 `.env`、无其它源码改动；t7 未改 t3 的 DATA/字段/SCOPES/TITLES（值与前版全等）。

### 6.2 F-02 与 verification 文档修订

- `docs/delivery/notification-studio-four-groups-coverage-verification.md` 顶部改 `PASS（round 2 修订，2026-12-24）` 并加 round 2 注记
  （1-15 行）；新增 §8（232-284 行）：8.1 确认 F-01/F-02 漏检并更正 round 1 PASS；8.2 记 4 条新 QUERY 全量 alias.column→model columns
  （81/0，修复前 82/1）；8.3 记 5 条 verify 命令复跑；8.4 修订结论。原 §0–§7 round 1 记录保留。
- 已读该更新，数字与本轮独立复核一致（81 引用 0 缺失、18/2、8/8、1.31s）。F-02（t4 漏检）已按 requiredFix 记录并修订 → resolved。

### 6.3 复审判定

- **F-01 = resolved**（原 blocker：不存在的 `t.data_coverage_json` 已删除，全量列引用 0 缺失，验证断言已加入）。
- **F-02 = resolved**（verification §8 已记漏检并修订结论）。
- 无新 findings；§4 的未验证项（2 个 PG 用例 SKIPPED、无真库/HTTP/E2E、D-06 只读库前提）仍在，不因本轮消失。
- t1 R-13/R-14/R-15/R-16/R-17 仍 PASS；t1 与 t2 的其余约束同 round 1 §2.2–§2.6。

**round 2 最终结论：verdict = pass（t7 修复后复核通过，建议进入集成）。**
