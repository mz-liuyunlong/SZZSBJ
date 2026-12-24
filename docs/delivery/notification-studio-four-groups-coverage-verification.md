# 通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖 独立验证报告

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FG-VER-001 |
| 任务 | t4 — 产品/销售/广告/仓库 菜单数据源：独立验证（逐条 AC + 复跑证据） |
| 团队 | notification-studio-menu-coverage-four-groups |
| 作者 | verifier（独立验证） |
| 日期 | 2026-12-24 |
| 验证对象 | t3 实现（`docs/delivery/notification-studio-four-groups-coverage-implementation.md`，NSC-FG-IMPL-001）对照 t1 需求（`docs/delivery/notification-studio-four-groups-coverage-requirements.md`，NSC-FG-REQ-001）与 t2 决策（`docs/data-sources/decisions/notification-studio-four-groups-decision.md`，NSC-FG-DEC-001） |
| 验证结论 | **PASS（round 2 修订，2026-12-24）** — 原 round 1 的 PASS 因漏检 F-01 已更正（见 §8）；t7 修复后 4 条新 QUERY 的 alias.column→model columns 全量检查 0 缺失、5 条 verify 命令全 exit 0；最终 verdict 以 t8 评审为准 |

> **Round 2 修订（t7 修复后，2026-12-24）**：原 round 1 的 §3.3「无来源字段 0」只核了 33 个 DATA 字段的来源列，**没有核 QUERY 的全部 alias.column 引用**，漏检
> F-01：`QUERIES["products_launch_tracking"]` 曾投影不存在的 `t.data_coverage_json`。t7 已删除该列（保留 `t.data_status`）并补无 DB 全量静态断言。
> 原报告 §0—§7 保留为 round 1 记录（其中 §3.3 的 PASS 表述按本条更正）；修复后复核见 §8。

## 0. 结论摘要

- **独立复跑全部通过（本轮实测，不是照抄 t3 报告）**：backend `pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider`
  → **18 passed, 2 skipped**，exit 0；`ruff check` → `All checks passed!`，exit 0；`ruff format --check` → `14 files already formatted`，exit 0；
  frontend `vitest run src/pages/settings/NotificationStudio.test.tsx src/pages/settings/safeUuid.test.ts` → **Test Files 2 passed (2), Tests 8 passed (8)**，exit 0；
  `npm run build` → `tsc -b && vite build` 成功，`✓ built in 1.34s`，exit 0。逐条见 §2。
- **独立逐页对照通过**：`DATA` 8→12 页、124→159 字段；新增 4 页 = `ads_sem_campaigns` 6、`sales_review_accelerator` 2、
  `products_new_product_analysis` 13、`products_launch_tracking` 14（6+2+13+14=35），与 t1 §3.1–§3.4 的候选白名单**逐页逐键同序、label/unit/choices 全等**；
  `list(DATA)[:8]` 原 8 个 key 顺序未变，`len(TITLES)==12` 且 `zip(DATA, TITLES, strict=True)` 同序同长；`SCOPES` 4 个新值 = `["store"], ["store"], ["store","sku"], ["store","sku"]`（t2 §2.1）。
- **无来源字段 0 个**：35 个新增字段中 33 个是来源表既有列（SQLAlchemy `__table__.columns` 逐项命中），2 个是 t1 §3.1 指定的同表同列算式
  `ctr` / `roas`；35 个字段全部出现在各自 `QUERIES` 的 SELECT 投影中，无 `select *`，无 `coalesce(...,0)`。
- **不适用页未被硬接**：t1 判 `需数据源决策` 5 页 + `不适用` 21 页（共 26 个 page_key）全部不在 `DATA`/`QUERIES`/`SCOPES`/`TITLES` 中；
  `set(DATA) == 原 8 个 key ∪ 4 个新 key`，无其它 key。
- **t1 §7.2 的可复现验收示例 AC-01…AC-13 独立重算全部 PASS**（24 条期望断言 + AC-12 的 `invalid page field` + AC-13 的 `None`，0 失败），见 §4。
- **未修改任何实现文件**：t3 的 8 个产物文件 SHA256 与本轮开始时的 `verdictStartSnapshot` 一致（§1.2）；本轮只新增本报告
  `docs/delivery/notification-studio-four-groups-coverage-verification.md`。
- 未发现阻断性缺陷；未验证项（2 个 PostgreSQL 用例 SKIPPED、未连真库/未发真实 HTTP、D-06 只读库前提未确认）见 §6。

## 1. 验证范围、方法与证据基线

### 1.1 方法

- 精读 t1 需求规格全文（561 行）与 t2 决策全文（521 行）、t3 实现报告（160 行）；并读实际改动
  `studio_sources.py` / `studio_runtime.py` / `test_studio.py` / `NotificationStudio.test.tsx` 与三份文档的 diff。
- 不信任实现者自述：§2 的数字全部来自**本轮实际执行的命令输出**；§3/§4 的数字来自**本轮自写只读 QA 脚本**对
  `app.modules.notification_rules.studio_sources`（`DATA` / `QUERIES` / `SCOPES` / `Spec` / `evaluate`）与
  `studio_runtime.TITLES` 的导入读取，以及对 t1 §2/§3 表格的解析。
- 自写 QA 脚本只放在 `%TEMP%`（`v_t4_qa.py`、`v_t4_ac.py`、`v_t4_model_probe.py`），不写入仓库：
  - `v_t4_qa.py`：**106 条断言，0 FAIL**（结构/计数 13、逐页字段 label/unit 16、choices/SCOPES/排除页 9、
    QUERY 投影与硬契约 33、源列存在性 33、`dim_lingxing_stores` 2 — 详见 §3）。
  - `v_t4_ac.py`：不调用实现者测试函数，仅用公开 `Spec.model_validate` + `evaluate` 重跑 AC-01…AC-13，**26 条检查 0 FAIL**。
  - 模型列存在性用 SQLAlchemy `__table__.columns.keys()` 读取（`WalmartSemPerformanceDaily`、`ReviewAcceleratorSnapshot`、
    `NewProductRegistry`、`NewProductPerformanceCurrent`、`NewProductTrackingCurrent`、`LingxingStoreDimension`）。
- 只读验证：未连数据库、未连生产、未调外部 API、未改 `.env`；`old-system/` 未触碰。

### 1.2 证据基线（t3 产物快照，验证开始前 = 验证结束后）

`team.json` 的 t4 `verdictStartSnapshot` 记录了 8 个 t3 文件的 SHA256/size/mtime；本轮开始与全部命令执行完之后各重算一次，
8 个文件 SHA256 完全相同（无任何实现文件被本轮验证改动）：

| 文件 | SHA256 | 字节 | mtime |
|---|---:|---:|---:|
| `backend/app/modules/notification_rules/studio_runtime.py` | `00454bfb51be76f7a5111fd72771b1c07bc6f98067b31b2949de92e172758de7` | 21939 | 10:51:18 |
| `backend/app/modules/notification_rules/studio_sources.py` | `e6b820fc8ab84f5b22160ef9cadb67f327f60d3537ba20a3a5450b8304ba04b6` | 27718 | 10:53:44 |
| `backend/tests/modules/notification_rules/test_studio.py` | `c78cc0177c5ce079c0ef9d204edf29cd31ba79577fabe14537ca432a840c07e9` | 56216 | 10:51:54 |
| `docs/api/notification-studio.md` | `8bf6cebf9015ab17f45d1ccd91b54d1605921e71864340c6180b22f1b0d6c69a` | 12496 | 10:52:23 |
| `docs/data-sources/decisions/notification-studio.md` | `9e6400e9834773035f70d6561b3f77ce42810443d2719d1fe3e3675c4d7c901b` | 9255 | 10:52:27 |
| `docs/delivery/notification-studio-four-groups-coverage-implementation.md` | `674044655114f386292839593e1731d5b62262c3b5579c49c287f6adef8c9ac5` | 18741 | 10:54:43 |
| `frontend/public/help/notification-studio.html` | `b190a262334552da9188228c0ce3151ac6c9472ef84365ffa1fd93ebe871fc57` | 3867 | 10:52:31 |
| `frontend/src/pages/settings/NotificationStudio.test.tsx` | `c10f378d46a01054e390ba7458af657b3361bc28f8111d89b62c1193a74e6462` | 6289 | 10:52:35 |

- **按 mtime 归因的 t3 改动窗口（10:49–10:56）**：上表 8 个文件 + `frontend/dist/help/notification-studio.html`
  （`npm run build` 产出的 public 副本，构建产物，非源码） = 全部落在 t3 `changedPaths` 白名单内，无其它源码文件。
- **边界**：`git status --short -- old-system` 为空，`old-system` 最新 mtime 为 2026-12-16（本轮未动）；`backend/alembic/versions`
  最新文件 mtime 为 2026-12-22（无本次新增迁移）；`.env`/`.env.*` 未改；无新表/新列/新索引。
- 工作区另有更早的未提交改动（`.gitignore`、`backend/app/main.py`、`navigation.ts` 等，mtime 12-21～12-23）与若干更早的
  交付文档，不属 t3、也不属本轮验证。

## 2. 实际复跑结果（独立执行）

命令均在 `<repo-root>` 下、2026-12-24 10:55–10:56 执行。本机 PowerShell 执行策略阻止 `npx.ps1`/`npm.ps1`，
使用等价的 `npx.cmd` / `npm.cmd`（与 t3 报告同一调用方式）。

| # | 命令 | exit | 实际输出摘要 | 判定 |
|---|---|---:|---|---:|
| 1 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | 首行 `.ss................. [100%]`；末行 **`18 passed, 2 skipped in 1.06s`**；`-rs`：`SKIPPED [2] tests\modules\notification_rules\_pg_support.py:26: notification P1 PostgreSQL tests require APP_ENV=test + TEST_DATABASE_URL` | PASS |
| 2 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` | PASS |
| 3 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` | PASS |
| 4 | `cd frontend && npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx src/pages/settings/safeUuid.test.ts` | 0 | `Test Files 2 passed (2)` / **`Tests 8 passed (8)`**；`NotificationStudio.test.tsx (6 tests)` 全 ✓（含 2 个新增：SEM 广告活动自动显示、新品表现带出字段），`safeUuid.test.ts (2 tests)` 全 ✓；Duration 6.24s | PASS |
| 5 | `cd frontend && npm.cmd run build` | 0 | `tsc -b && vite build`；`11246 modules transformed`；`✓ built in 1.34s`；仅既有 chunk >500kB warning（`index-Csi_022F.js 6,355.40 kB`） | PASS |

补充细节：

- `pytest --collect-only -q`：**20 tests collected**（既有 15 个 + 新增 5 个 `test_four_group_*`；无删除既有用例）。
  2 个 skipped 为 `test_studio_pg`、`test_actual_model_projections_and_empty_rollback`（无 `APP_ENV=test`+`TEST_DATABASE_URL` 的基线 skip）。
- vitest 的 stderr 有 jsdom `getComputedStyle() pseudo-elements` Not implemented 告警，属测试环境噪声，不影响 exit 0。
- `npm run build` 重新生成 `frontend/dist` 构建产物（已忽略），未改任何源码。
- 复跑后再次校验 §1.2 的 8 个 SHA256 == 快照 → 验证过程未改实现文件。

## 3. 逐页核对 t1 的可接入清单（DATA / QUERIES / SCOPES / TITLES）

### 3.1 四组 36 页台账复核（解析 t1 §2.1–§2.4）

- 解析出 36 行、36 个不重复 page_key；group 计数 `products 9 / sales 7 / ads 11 / warehouse 9`；结论计数
  `已覆盖 6 / 可接入 4 / 需数据源决策 5 / 不适用 21`；`DATA=是` 6 行 — 与 t1 §1.2 一致。
- 实现后 `set(DATA) ∩ 四组 36 页` = **10**（原 6 已覆盖 + 4 新增），`不在 DATA` = **26**（=5 需决策 + 21 不适用）；
  `DATA` 中另 2 个 key（`pmc_purchase_board`、`data_center_task_center`）不在四组 — 与 t1 §1.3 一致（本轮只动可接入 4 页，未扩范围）。

### 3.2 新增 4 页逐页对照（与 t1 §3 候选白名单、t2 §2.1 一致）

| page_key | 组 | t1 §3 候选字段数 | `len(DATA[k])` 实测 | t1 §3 字段键集合==DATA 键（顺序） | label/unit 一致 | SCOPES 实测（t2 建议） |
|---|---:|---:|---:|---:|---:|---:|
| `ads_sem_campaigns` | ads | 6 | 6 | ✓ 同序 `impressions, clicks, ad_spend, sales, ctr, roas` | 6/6 ✓ | `["store"]` ✓ |
| `sales_review_accelerator` | sales | 2 | 2 | ✓ 同序 `reviews_collected, status` | 2/2 ✓ | `["store"]` ✓ |
| `products_new_product_analysis` | products | 13 | 13 | ✓ 同序（score…return_rate_units_pct） | 13/13 ✓ | `["store","sku"]` ✓ |
| `products_launch_tracking` | products | 14 | 14 | ✓ 同序（wfs_available_qty…final_result） | 14/14 ✓ | `["store","sku"]` ✓ |
| **合计** | | **35** | **35** | ✓ | 35/35 ✓ | |

- 逐页 `list(DATA[k]) == t1 §3 解析的字段键列表`（顺序也相等）；无多字段、无缺字段。
- `status` choices（5 个显示值：ENROLLED=报名中 / COMPLETED=已完成 / EXPIRED=已过期 / UNENROLLED=已退出 / CANCELLED=已取消）、
  `final_result` choices（打品成功 / 打品失败）与 t1 §3.2/§3.4 完全一致；其余 33 个数值/派生字段 `choices=={}`（无意外枚举）。
- 同页中文 label 无重复（4 页均 ✓）。
- `TITLES` 末尾 4 个与 DATA 同序：`ads_sem_campaigns`→「SEM 广告活动」、`sales_review_accelerator`→「评价加速器」、
  `products_new_product_analysis`→「新品表现」、`products_launch_tracking`→「打品跟踪」；`len(TITLES)==12` 且
  `zip(DATA, TITLES, strict=True)` 通过（t1 R-13 要求）。
- 总量：`len(DATA)=len(QUERIES)=len(SCOPES)=len(TITLES)=12`；`set(DATA)==set(QUERIES)==set(SCOPES)==set(TITLES)`（差集 0）；
  逐页字段数 `[15,9,16,30,24,4,10,16,6,2,13,14]`，合计 159 = 原 124 + 35；原 8 页 prefix 计数 = 124（与 t1 §1.3 基线一致，顺序未变）。

### 3.3 来源与 QUERY 硬契约（无来源字段 0）

- **33 个非派生字段的来源列**在对应 SQLAlchemy model 的 `__table__.columns` 中逐项存在（33 条检查，0 缺失）：
  `ads_sem_campaigns` → `WalmartSemPerformanceDaily`（impressions/clicks/ad_spend/sales）；
  `sales_review_accelerator` → `ReviewAcceleratorSnapshot`（reviews_collected/status）；
  `products_new_product_analysis` → `NewProductPerformanceCurrent`（score、sales_units…return_rate_units_pct，13 列）；
  `products_launch_tracking` → `NewProductTrackingCurrent`（wfs_available_qty…final_result，14 列）。
- **2 个派生字段是 t1 同表同列算式**：`round(100.0*d.clicks/nullif(d.impressions,0),2) AS ctr`、
  `round(d.sales/nullif(d.ad_spend,0),2) AS roas`；0 分母 → NULL（`nullif`，不 `coalesce（…,0）`）。
- **35/35 字段**在各自 `QUERIES[k]` 的投影文本中可找到；三契约列 `obj` / `label` / `observed` 均由 `AS` 选出；
  `WHERE source_account_ref=:account`；无 `select *`；QUERY 中的 `coalesce` 仅用于 `label` 拼接（campaign_name/sku/msku 兜底），
  没有任何数值 `coalesce(...,0)`。
- 逐页 QUERY 关键点（与 t1 §3 的要求逐一对照）：

| page_key | FROM / JOIN | 过滤 | 契约/scope 列 | 其它 |
|---|---|---|---|---:|
| `ads_sem_campaigns` | `ods_walmart_sem_performance_daily d` | `d.source_account_ref=:account AND d.missing_since IS NULL` | obj=jsonb_build_array(store_id,report_date,campaign_id,item_id)::text；observed=last_seen_at；store_id、store_name（`dim_lingxing_stores` 标量子查询） | 同表算式 ctr/roas |
| `sales_review_accelerator` | `ods_walmart_review_accelerator_snapshots d` | `... AND d.date_range='7DAYS'` | obj=jsonb_build_array(store_id,snapshot_date,item_id)；observed=synced_at；store_id、store_name（`dim_lingxing_stores`） | 7DAYS 约束保证「近7天」标签 |
| `products_new_product_analysis` | `biz_new_product_registry r JOIN biz_new_product_performance_current p ON p.registry_id=r.id` | `r.source_account_ref=:account AND r.is_currently_tagged` | obj=jsonb_build_array(r.store_id,r.item_id)；observed=p.calculated_at；store_id、store_name、`r.sku AS local_sku` | scope sku 用 local_sku |
| `products_launch_tracking` | `biz_new_product_tracking_current t JOIN biz_new_product_registry r ON r.id=t.registry_id` | `r.source_account_ref=:account AND r.is_currently_tagged` | obj=jsonb_build_array(r.store_id,r.item_id)；observed=t.calculated_at；store_id、store_name、`r.sku AS local_sku` | 同 3.3 |

- `dim_lingxing_stores` 的 `source_account_ref/store_id/store_name` 列存在（`LingxingStoreDimension` metadata 命中）；
  `store_name` 走 `dim_lingxing_stores` 是 t2 §5.6 E-02 允许的既有维表 join。
- `SCOPES` 只用了既有 `store`/`sku` 两个值（`owner` 未放），与 t1 §3.1–3.4 / t2 §2.1 建议一致。

### 3.4 排除页未硬接、无扩范围

- t1 判 `需数据源决策` 的 5 个 key（`products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、
  `ads_keyword_library`、`ads_campaigns`）+ `不适用` 的 21 个 N-01…N-21 key = **26 个**，全部**不在** `DATA`/`QUERIES`/`SCOPES`/`TITLES`；
  与 `set(DATA)` 的交集为空（0）。
- `set(DATA) == 原 8 个 key ∪ 4 个新 key`（无其它 key）；`已覆盖 6` 全部 ⊆ 原 8 个 key（未重复改）。
- `DATA` 中没有任何来自 §4/§5 的 page；`ads_campaigns`（mock-only）等未出现。

### 3.5 旧 8 页未改（核对范围）

- `list(DATA)[:8]` 顺序 = 原 8 个 key：`pmc_purchase_board, data_center_task_center, products_listing_management,
  sales_daily_sales, sales_order_profit, warehouse_wfs_fee_alert, products_product_management, warehouse_inventory_alert`；
  逐页计数 `[15,9,16,30,24,4,10,16]` 合计 124，与 t1 §1.3 基线一致；`len(DATA)` 12 的增量 35 全在新 4 页。
- 未改既有 8 页的测试断言仍 pass（`test_field_coverage_catalog_counts_and_order`、`test_field_coverage_metadata_matches_spec` 等）。
- 说明：t3 前的逐字段 metadata 快照未在 team state 中留存，**未做逐字节 metadata 对比**（见 §6）；以上为计数/顺序/既有测试通过的
  间接证据，未见任何反向迹象。

## 4. 逐条 AC（t1 §7.2 AC-01…AC-13）独立结果

自写 `v_t4_ac.py`：不调用实现者测试函数，构造 `Spec.model_validate({...rule 基本字段, k, conditions:[{key,op,value}]})` 后直接
`evaluate(spec, row)`。**26 条检查 0 FAIL**。

| AC | 页面(page_key) | 字段 | 条件 | 独立结果 | 判定 |
|---|---|---|---|---:|
| AC-01 | ads_sem_campaigns | `impressions` | 大于 / 1000 | 1200→True，800→False，{}→None | PASS |
| AC-02 | ads_sem_campaigns | `ad_spend` | 大于 / 100 | 150→True，20→False | PASS |
| AC-03 | ads_sem_campaigns | `ctr` | 小于 / 1 | 0.5→True，1.2→False | PASS |
| AC-04 | ads_sem_campaigns | `roas` | 小于 / 2 | 1.5→True，3.0→False | PASS |
| AC-05 | sales_review_accelerator | `reviews_collected` | 大于 / 10 | 12→True，3→False，{}→None | PASS |
| AC-06 | sales_review_accelerator | `status` | 属于 / ["报名中"] | "ENROLLED"→True，"EXPIRED"→False | PASS |
| AC-07 | products_new_product_analysis | `score` | 小于 / 60 | 55→True，80→False | PASS |
| AC-08 | products_new_product_analysis | `acos_pct` | 大于 / 30 | 35→True，10→False | PASS |
| AC-09 | products_new_product_analysis | `profit_margin_pct` | 小于 / 10 | 5→True，15→False | PASS |
| AC-10 | products_launch_tracking | `cumulative_sales_units` | 大于 / 100 | 150→True，50→False | PASS |
| AC-11 | products_launch_tracking | `final_result` | 属于 / ["打品成功"] | "打品成功"→True，"打品失败"→False | PASS |
| AC-12 | 任意页 | 不存在键 `not_a_field` | — | `ValueError: invalid page field`（Pydantic ValueError，1 validation error） | PASS |
| AC-13 | ads_sem_campaigns | `impressions` | 大于 / 1000，空 row | `{}`→None（→collect 记 MISSING_FACTS，非 False/0） | PASS |

补充独立抽查：`test_four_group_new_pages_validation_and_render` 覆盖的非法 choices/数值用枚举 op/messageFields/body 变量/
`scope="owner"`→ValueError，未知 page 等均被拒；`rt.render` 输出包含单位与枚举显示值（由 pytest 18 passed 覆盖）。

## 5. t1 R-13 / R-14 / R-15 对照（t3 可执行部分）

| 编号 | 判定 | 独立证据（摘要） |
|---|---:|---|
| R-13 DATA 形状 | PASS | §3.1–3.2：`len(DATA)==12`、`set(DATA)==set(QUERIES)`、`list(DATA)[:8]` 原序、`len(TITLES)==12`、`zip(...,strict=True)` 通过；原 8 页 124 字段计数不变 |
| R-14 测试/文档同步 | PASS | §2：pytest 18 passed/2 skipped、ruff check/format、vitest 8 passed、build exit 0；文档 diff 有「产品/销售/广告/仓库覆盖」新节（docs/api/notification-studio.md、docs/data-sources/decisions/notification-studio.md、frontend/public/help/notification-studio.html）及实现报告存在 |
| R-15 不越界 | PASS | §1.2 按 mtime：仅 8 个 t3 文件（+ 构建产物 dist 副本）改动；`old-system` 未动（mtime 12-16、git status 空）；alembic 最新 mtime 12-22 无新增；无 .env；无 `navigation.ts`/`studio_api.py` 改动；无新表 |

## 6. 未验证项、风险与观察

### 6.1 未验证项

1. **2 个 PostgreSQL 用例 SKIPPED**：`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`
   （`pytest -rs`：`SKIPPED [2] ... _pg_support.py:26: notification P1 PostgreSQL tests require APP_ENV=test + TEST_DATABASE_URL`）。
   因此新增 4 条 QUERIES 的 SQL **未在真实 PostgreSQL 执行**；本轮只做静态核对（SELECT 别名覆盖 35/35、`obj/label/observed`
   存在、`source_account_ref=:account`、`missing_since IS NULL`、`date_range='7DAYS'`、`is_currently_tagged`、join 表列名存在
   via SQLAlchemy metadata）。→ 最大未验证项；建议有 PG 环境时复跑这 2 个用例。
2. **无真实 HTTP / 无 DB 实测**：未调 `GET /api/business-rules/notification-studio` 实际 HTTP（`studio_api.py` 的 `pages=DATA` 未改，直接 import `DATA` 验证）；未连数据库/生产；无浏览器 E2E。
3. **D-06 只读库前提未确认**：`NEW_PRODUCTS_READ_DATABASE_URL` 若生产单独配置独立只读连接，`studio_runtime.collect` 用主 session
   是否可读 `biz_new_product_*_current` 属环境/负责人确认，本轮无法验证（t1 §9.1 D-06 / t2 §5.6 E-01 已记录）。
4. **旧 8 页 metadata 未逐字节对比**：t3 前快照未留存，仅以 t1 §1.3 计数（124/逐页）与既有测试仍通过为间接证据（§3.5）。
5. 未复核全文语义正确性：仅核关键 diff 句与字段表；未全量跑其它测试目录（只跑了 t3 的 verify 命令）。

### 6.2 非阻断观察

- `sample`/`initial`/`op` 是 UI 演示合成值（t1 声明），不是业务阈值；`initial`/`sample` 的取值与 t1 §3.1–3.2 建议一致（3.3/3.4 t1 未给具体值，实现自定合理值）。
- `is_currently_tagged` 过滤：t1 §3.3 写「可带…本轮只作参考」，实现采用该过滤（对 t2 §5.7 的可选条件），静态一致，非缺陷。
- `reviews_collected` 的「近7天」标签依赖 QUERY `date_range='7DAYS'`，已静态确认（t1 §3.2 的约束）。
- vitest stderr 的 jsdom `getComputedStyle()` 告警、build chunk 体积 warning 为环境噪声/既有基线，不是失败。
- 本轮体检无其它 FAIL。

## 7. t4 验收标准逐条判定

| # | t4 验收标准 | 结果 | 证据 |
|---|---|---:|---|
| 1 | 独立复跑 t3 的验证命令（backend test_studio.py、ruff、frontend vitest/build）并记录真实 exit/输出 | **PASS** | §2：5 条命令全部 exit 0；18 passed 2 skipped；ruff check/format pass；vitest 8 passed (8)；build ✓ 1.34s |
| 2 | 逐页核对 t1 的可接入清单：新增 DATA/QUERIES/SCOPES/TITLES 与 t1/t2 一致；不存在无来源字段；不适用页未被硬接 | **PASS** | §3：4 页 35 字段 = t1 §3 白名单逐键同序；106 QA 断言 0 FAIL；排除 26 页不在四表；无来源字段 0 |
| 3 | 写 docs/delivery/notification-studio-four-groups-coverage-verification.md，含逐条 AC PASS/FAIL、命令证据、未验证项；不改实现文件 | **PASS** | 本文件 §2/§4/§6；§1.2 的 8 个 SHA256 == 快照（验证前后一致）；本轮仅新增本报告 |

**总体：PASS。无 FAIL，无阻断项。** 建议 t5 评审 / captain 集成；有 PG 环境时请复跑 §6.1 的 2 个 skipped 用例。

## 8. Round 2 复核修订（t7 修复后，2026-12-24）

### 8.1 漏检 F-01 的确认与更正

- t5 评审 F-01（blocker）：`QUERIES["products_launch_tracking"]` 的 SELECT 投影曾引用 `t.data_coverage_json`，但
  `NewProductTrackingCurrent.__table__.columns` 没有 `data_coverage_json` 列（该列只在 `NewProductPerformanceCurrent`；
  tracking 只有 `data_status`）。PostgreSQL 执行会报 `column t.data_coverage_json does not exist`，该页 `collect` 直接失败。
- 漏检确认（F-02，medium）：本报告 §3.3 的「无来源字段 0」只核了 33 个 DATA 字段的来源列（`__table__.columns`），
  **没有把 4 条新 QUERY 的全部 `alias.column` 引用逐项对 `__table__.columns` 检查**；§6.1 已记 2 个 PG 用例 SKIPPED，
  但没有推出「QUERY 列名未验证」的后果 → 原 round 1 的 PASS 判定过宽，现按本条更正。
- t7 修复（仅 `backend/app/modules/notification_rules/studio_sources.py`）：从 `QUERIES["products_launch_tracking"]`
  的 SELECT 投影删除 `t.data_coverage_json`，保留 `t.data_status`（与 t1 §3.4 的查询所需列一致）；其余 3 条新 QUERY 未改，DATA/字段/SCOPES/TITLES 未改。
- 已核对：`NewProductTrackingCurrent.__table__.columns` 无 `data_coverage_json`、有 `data_status`；`NewProductPerformanceCurrent` 有 `data_coverage_json`。

### 8.2 新增无 DB 静态断言：4 条新 QUERY 全量 alias.column → model columns

`studio_sources.query_column_reference_issues()`（t7 新增，无 DB）把每条新 QUERY 的每个 `alias.column` 引用逐一断言
∈ 对应 SQLAlchemy model 的 `__table__.columns`（alias 绑定：ads_sem_campaigns 的 d→WalmartSemPerformanceDaily、s→LingxingStoreDimension；
sales_review_accelerator 的 d→ReviewAcceleratorSnapshot、s→LingxingStoreDimension；products_new_product_analysis 的
r→NewProductRegistry、p→NewProductPerformanceCurrent；products_launch_tracking 的 r→NewProductRegistry、t→NewProductTrackingCurrent）。
模块导入时执行 `QUERY_COLUMN_ISSUES = query_column_reference_issues(); assert not QUERY_COLUMN_ISSUES`（无 DB），返回 `{}`。

| page_key | alias.column 引用数（修复后） | 缺失 | 修复前 |
|---|---:|---:|---:|
| ads_sem_campaigns | 16 | 0 | 16 / 0 |
| sales_review_accelerator | 13 | 0 | 13 / 0 |
| products_new_product_analysis | 26 | 0 | 26 / 0 |
| products_launch_tracking | 26 | 0 | **27 / 1（t.data_coverage_json）** |
| 合计 | **81** | **0** | 82 / 1 |

4 条 QUERY 的 alias 集合分别为 {d,s}、{d,s}、{p,r}、{r,t}，全部在上述绑定内，无未识别 alias；
允许的 pseudo 列（scope_code / scope_label / origin）由 `scoped_source` 生成，不在 QUERY 文本中。可复跑断言（无 DB）：
`from app.modules.notification_rules.studio_sources import query_column_reference_issues; assert query_column_reference_issues() == {}`
→ 实测 `{}`、exit 0。

### 8.3 t7 复跑 t3 verify 的 5 条命令（修复后，实际输出）

| # | 命令 | exit | 实际输出摘要 | 判定 |
|---|---|---:|---|---:|
| 1 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `.ss................. [100%]` → **18 passed, 2 skipped in 1.02s** | PASS |
| 2 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` | PASS |
| 3 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` | PASS |
| 4 | `cd frontend && npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx src/pages/settings/safeUuid.test.ts` | 0 | `Test Files 2 passed (2)` / **`Tests 8 passed (8)`** | PASS |
| 5 | `cd frontend && npm.cmd run build` | 0 | `tsc -b && vite build`，`✓ built in 1.31s`，仅既有 chunk warning | PASS |

2 个 PostgreSQL 用例仍因无 `APP_ENV=test` + `TEST_DATABASE_URL` 按基线 SKIP（`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`）；
有 PG 环境时请复跑 `test_actual_model_projections_and_empty_rollback`（修复前它会因 `t.data_coverage_json` 报错；修复后应通过）。

### 8.4 修订后的 verification 结论

原 round 1「无来源字段 0」只覆盖 DATA 字段、漏检 F-01；**经 t7 修复并补 4 条新 QUERY 的 alias.column → model columns
全量无 DB 静态断言后：81 个引用 0 缺失；5 条 verify 命令全 exit 0 → round 2 复核结论：修复通过（PASS）**。
2 个 PG 用例 SKIPPED、无真库/HTTP/E2E、D-06 只读库前提未确认等未验证项同 §6.1，不因本轮修订消失。最终 verdict 由 t8 独立评审给出。
