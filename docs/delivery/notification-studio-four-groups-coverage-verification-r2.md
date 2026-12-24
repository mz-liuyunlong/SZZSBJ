# 通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖 独立验证报告（round 2 · t7 修复后当前字节复验）

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FG-VER-002 |
| 任务 | t9 — 产品/销售/广告/仓库 菜单数据源：t7 修复后当前字节复验（round 2） |
| 团队 | notification-studio-menu-coverage-four-groups |
| 作者 | verifier（独立验证） |
| 日期 | 2026-12-24 |
| 验证对象 | t7 修复后的当前字节（`backend/app/modules/notification_rules/studio_sources.py`，SHA256 `1889089661613db3a84a01e218b2377efe3fcc1be0c3fd7e0d9949ab057f91f1`，29628 字节） |
| 前序 | t1 需求 NSC-FG-REQ-001 / t2 决策 NSC-FG-DEC-001 / t4 round 1 验证 NSC-FG-VER-001（旧字节 SHA256 `e6b820…`，已因 t7 改字节失效）/ t5 评审 needs_revision（F-01、F-02）/ t7 修复 |
| 验证结论 | **PASS（当前字节，round 2）** — F-01 已修复、F-02 的静态断言补充生效、5 条验证命令 exit 0、35 字段/12 页/159 字段未回退；未验证项见 §5 |

> 这是 **t4 旧 verdict 失效后的现字节重验**。t4 的 round 1 PASS 只覆盖旧 `studio_sources.py`（SHA256 `e6b820fc8ab84f5b22160ef9cadb67f327f60d3537ba20a3a5450b8304ba04b6`，27718 字节）；
> t5 评审发现 F-01（`QUERIES["products_launch_tracking"]` 引用不存在的 `t.data_coverage_json`），t7 修复后字节已变。
> 本报告只对 **t9 `verdictStartSnapshot` 的当前 9 个 artifact** 负责（§1.2）。

## 0. 结论摘要

- **F-01 已修复（已独立核对 t7 diff）**：`QUERIES["products_launch_tracking"]` 的 SELECT 投影从
  `…t.return_rate_units_pct,t.final_result,t.data_status,t.data_coverage_json` 改为 `…t.return_rate_units_pct,t.final_result,t.data_status`
  ——只删了 `t.data_coverage_json`（当前该 QUERY 文本中 `data_coverage_json` 出现 **0 次**），保留 `t.data_status`（出现 1 次）；
  `products_new_product_analysis` 里合法的 `p.data_coverage_json` 仍在。`NewProductTrackingCurrent` 45 列确认**无** `data_coverage_json`、**有** `data_status`。
- **F-02 的静态断言补充生效**：`studio_sources.query_column_reference_issues()` 存在且可调用，`query_column_reference_issues() == {}`、
  模块级 `QUERY_COLUMN_ISSUES == {}`；独立复核 4 条新 QUERY 的 `alias.column` 去重引用 **81 个（16/13/26/26）、0 缺失、0 未知 alias**；
  把 `t.data_coverage_json` 临时加回内存副本会得到 `{'products_launch_tracking': ['t.data_coverage_json']}`（27/页、总 82）→ 断言能抓住旧缺陷。
- **复跑 5 条验证命令（t7 后当前字节，11:11–11:12 独立执行）全 exit 0**：pytest `18 passed, 2 skipped in 1.03s`；
  ruff check `All checks passed!`；ruff format --check `14 files already formatted`；vitest `Test Files 2 passed (2)` / `Tests 8 passed (8)`；
  npm run build `✓ built in 1.27s`。
- **未回退**：`len(DATA)=12` 页、159 字段、逐页 `[15,9,16,30,24,4,10,16,6,2,13,14]`、新 4 页 6/2/13/14=35 与 t1 §3 白名单一致；
  SCOPES/TITLES 未变；重跑 round 1 的 106 条 QA 断言 0 FAIL、AC-01…AC-13 的 26 条检查 0 FAIL。
- **当前文件 sha256 已记录**（§1.2）：9 个 artifact 与 t9 `verdictStartSnapshot` 完全相等；相对 t4 旧快照，共同 8 个文件中**只有
  `studio_sources.py` 的 sha 变了**（`e6b820…`→`188908…`，27718→29628），另新增 `verification.md` 快照项（t7 更新）。
- 未发现新的阻断缺陷。未验证项：2 个 PostgreSQL 用例仍 SKIPPED（无 `APP_ENV=test` + `TEST_DATABASE_URL`）→ QUERY 仍未在真 PG 执行；
  无真库/HTTP/E2E；D-06 只读库前提未确认（§5）。

## 1. 验证范围、方法与当前证据基线

### 1.1 范围与方法

- 只做读验证：读 t1/t2/t4 报告、t5 评审（F-01/F-02）、t7 修复后的实际文件并复跑命令；**只新增本报告**
  `docs/delivery/notification-studio-four-groups-coverage-verification-r2.md`，未改 `backend/`、`frontend/`、`old-system/`。
- 独立自写只读脚本（`%TEMP%`，不入仓库）：
  - `v_t9_qa.py`：**26 条检查，0 FAIL**（快照/哈希 5、F-01 6、query_column_reference_issues 5、独立 alias.column 扫描 3、
    负控 1、数据形状 6）。
  - 重跑 round 1 的 `v_t4_qa.py`（106 条断言）→ **106 PASS / 0 FAIL**；`v_t4_ac.py`（AC-01…AC-13）→ **26 条检查 0 FAIL**。
- 独立 diff 核对法：由当前 `studio_sources.py` 字节，**从新增函数块起点截断、仅在原 `t.data_status` 后补回 `,t.data_coverage_json`**，
  得到的字节 SHA256 恰等于 t4 旧快照 `e6b820fc…`、长度 27718 → 证明 t7 对 `studio_sources.py` 的全部改动就是「删 1 处列引用 +
  新增 1 个静态断言块」，没有别的改动。

### 1.2 当前证据基线（t9 verdictStartSnapshot，验证开始前 = 验证结束后）

| 文件 | 当前 SHA256 | 字节 | 与 t4 旧快照比 |
|---|---:|---:|---|
| `backend/app/modules/notification_rules/studio_sources.py` | `1889089661613db3a84a01e218b2377efe3fcc1be0c3fd7e0d9949ab057f91f1` | 29628 | **变**（旧 `e6b820…`，27718） |
| `backend/app/modules/notification_rules/studio_runtime.py` | `00454bfb51be76f7a5111fd72771b1c07bc6f98067b31b2949de92e172758de7` | 21939 | 同 |
| `backend/tests/modules/notification_rules/test_studio.py` | `c78cc0177c5ce079c0ef9d204edf29cd31ba79577fabe14537ca432a840c07e9` | 56216 | 同 |
| `docs/api/notification-studio.md` | `8bf6cebf9015ab17f45d1ccd91b54d1605921e71864340c6180b22f1b0d6c69a` | 12496 | 同 |
| `docs/data-sources/decisions/notification-studio.md` | `9e6400e9834773035f70d6561b3f77ce42810443d2719d1fe3e3675c4d7c901b` | 9255 | 同 |
| `docs/delivery/notification-studio-four-groups-coverage-implementation.md` | `674044655114f386292839593e1731d5b62262c3b5579c49c287f6adef8c9ac5` | 18741 | 同 |
| `docs/delivery/notification-studio-four-groups-coverage-verification.md` | `cc351dcf2bb969989d81863ab6602bdeab0d0dce338491e1138632cdaf75f9e9` | 27973 | t4 报告被 t7 更新（不在 t4 8 快照内） |
| `frontend/public/help/notification-studio.html` | `b190a262334552da9188228c0ce3151ac6c9472ef84365ffa1fd93ebe871fc57` | 3867 | 同 |
| `frontend/src/pages/settings/NotificationStudio.test.tsx` | `c10f378d46a01054e390ba7458af657b3361bc28f8111d89b62c1193a74e6462` | 6289 | 同 |

- `t9 verdictStartSnapshot` 共 9 个 artifact（`t5 verdictStartSnapshot` 与 `t4 reviewedArtifacts` 的 8 个前基线完全一致）。
  共同 8 个 artifact 中只有 `studio_sources.py` SHA 变；`verification.md` 是 t7 更新后新列入的 snapshot 项；
  **9/9 当前文件 SHA256/size 与快照完全相等**（验证开始与全部命令后各重算一次，一致）。
- 比较 t5/t4 旧快照 → t9 当前：只有 `studio_sources.py` 的字节变化（`e6b820…`→`188908…`，+1910 字节）与
  `docs/delivery/notification-studio-four-groups-coverage-verification.md` 被 t7 更新（`27973` 字节）→ 无其它文件改动。
- `old-system/` 未动；`backend/alembic/versions` 无新文件（最新 mtime 12-22）；无 .env 改动；无新表。

## 2. t7 diff 独立核对（F-01 / F-02）

### 2.1 F-01：只删 `QUERIES["products_launch_tracking"]` 的 `t.data_coverage_json`，保留 `t.data_status`

| 核对项 | t4 旧字节 | 当前（t7 后） | 判定 |
|---|---:|---:|---:|
| `QUERIES["products_launch_tracking"]` 含 `t.data_coverage_json` | 是 | **否（0 次）** | 已删 ✓ |
| `QUERIES["products_launch_tracking"]` 含 `t.data_status` | 是 | **是（1 次）** | 保留 ✓ |
| `QUERIES["products_new_product_analysis"]` 的 `p.data_coverage_json` | 是 | 是 | 合法保留（该模型有该列）✓ |
| `NewProductTrackingCurrent.__table__.columns` 有 `data_coverage_json` | — | **否**（45 列） | 证实旧引用不存在该列 |
| `NewProductTrackingCurrent.__table__.columns` 有 `data_status` | — | **是** | 保留列存在 ✓ |
| `NewProductPerformanceCurrent.__table__.columns` 有 `data_coverage_json` | — | **是** | 该页保留合法 ✓ |

- 当前 `products_launch_tracking` QUERY 结尾为 `…t.return_rate_units_pct,t.final_result,t.data_status\n FROM biz_new_product_tracking_current t JOIN biz_new_product_registry r …`；
  t4 旧字节同处为 `…t.return_rate_units_pct,t.final_result,t.data_status,t.data_coverage_json` → 精确删掉 `,t.data_coverage_json`。
- 逐字节重建校验：当前文件截断新增块后补回该字段后缀 == t4 旧 SHA `e6b820…`/27718 → 除「删该列 + 新增断言块」外无其它改动。
- 其他 3 条新 QUERY 的文本未变（文件整体只有上述差别，见 §1.2）；DATA 字段列表从未含 `data_coverage_json`（它不是 DATA 条件字段）。

### 2.2 F-02：新增无 DB 静态断言 `query_column_reference_issues()`

- `studio_sources.query_column_reference_issues()` 存在（`studio_sources.py:552-584`），无参可调用、返回 `{}`；
  模块导入时 `QUERY_COLUMN_ISSUES = query_column_reference_issues(); assert not QUERY_COLUMN_ISSUES`（`:587-588`，无 DB）→ `QUERY_COLUMN_ISSUES == {}`。
- 函数的 alias 绑定：`ads_sem_campaigns` {d→WalmartSemPerformanceDaily, s→LingxingStoreDimension}；
  `sales_review_accelerator` {d→ReviewAcceleratorSnapshot, s→LingxingStoreDimension}；
  `products_new_product_analysis` {r→NewProductRegistry, p→NewProductPerformanceCurrent}；
  `products_launch_tracking` {r→NewProductRegistry, t→NewProductTrackingCurrent}。
- **独立复核（不用其函数，仅正则取 `alias.column` 对 `__table__.columns`）**：4 条新 QUERY 去重引用
  **16 / 13 / 26 / 26 = 81**，缺失 **0**、未知 alias **0**；与 t7 的 81 一致（旧 82/1 的差 = 被删的 1 个 `t.data_coverage_json`）。
- **负控**：在内存副本把 `t.data_coverage_json` 加回 `products_launch_tracking` → 每页去重引用 27（总 82）且
  `query_column_reference_issues() == {'products_launch_tracking': ['t.data_coverage_json']}` → 断言确实能抓住旧缺陷（非空转）。
- 非阻断观察（低）：函数用 `if alias in columns and column not in columns[alias]`，**未知 alias 不会被报 issue**（静默跳过）；
  本轮独立扫描未出现未知 alias（0），不影响结论。建议后续如加新 alias 时先断言 alias ∈ 绑定集合。
- F-02 的 round 1 漏检已由 t7 在 `verification.md` §8 更正（§8.1/§8.2），并列入本轮复核；原 round 1「无来源字段 0」的
  只核 33 个 DATA 字段之说不再作为当前字节的完整证据 —— 本轮补了 81 个 alias.column 全量检查。

## 3. t7 后 5 条验证命令独立复跑（当前字节）

命令在 `<repo-root>` 下、2026-12-24 11:11–11:12 执行（`npx.cmd`/`npm.cmd` 等价调用，原因同 round 1）：

| # | 命令 | exit | 实际输出摘要 | 判定 |
|---|---|---:|---|---:|
| 1 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `.ss................. [100%]` → **`18 passed, 2 skipped in 1.03s`**；`-rs`：`SKIPPED [2] ... _pg_support.py:26: notification P1 PostgreSQL tests require APP_ENV=test + TEST_DATABASE_URL` | PASS |
| 2 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` | PASS |
| 3 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` | PASS |
| 4 | `cd frontend && npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx src/pages/settings/safeUuid.test.ts` | 0 | `Test Files 2 passed (2)` / **`Tests 8 passed (8)`**（NotificationStudio.test.tsx 6 tests + safeUuid.test.ts 2 tests；Duration 6.50s） | PASS |
| 5 | `cd frontend && npm.cmd run build` | 0 | `tsc -b && vite build`；`11246 modules transformed`；`✓ built in 1.27s`；仅既有 chunk-size warning | PASS |

- pytest 仍是 20 tests collected（`18 passed, 2 skipped`），与 t4/t7 一致；2 skipped 仍是 `test_studio_pg`、`test_actual_model_projections_and_empty_rollback`。
- vitest stderr 的 jsdom `getComputedStyle() pseudo-elements` 告警与 build chunk warning 属环境噪声/既有基线，非失败。
- 复跑后 9 个 artifact 的 SHA256/size 仍 == `t9 verdictStartSnapshot`（§1.2 已重算）→ 本轮未改实现文件。

## 4. 回归核对：35 字段 / 12 页 / 159 字段未变

| 检查 | 实测 | 判定 |
|---|---:|---:|
| `len(DATA)` | 12 | ✓ |
| 逐页字段数 | `[15,9,16,30,24,4,10,16,6,2,13,14]` | ✓ 与 t4 一致 |
| 字段合计 | 159（=124+35） | ✓ |
| 新增 4 页字段数 | 6 / 2 / 13 / 14 | ✓ |
| 新增 page key 顺序 | `ads_sem_campaigns, sales_review_accelerator, products_new_product_analysis, products_launch_tracking` | ✓ |
| `len(QUERIES)` / `len(SCOPES)` / `len(TITLES)` | 12 / 12 / 12 | ✓ |
| `SCOPES` 新增 | `["store"], ["store"], ["store","sku"], ["store","sku"]` | ✓ |
| `TITLES` 新增 | SEM 广告活动 / 评价加速器 / 新品表现 / 打品跟踪 | ✓ |
| round 1 `v_t4_qa.py` 106 条断言 | 106 PASS / 0 FAIL | ✓ |
| round 1 AC-01…AC-13 `v_t4_ac.py` 26 条检查 | 0 FAIL | ✓ |

- `test_studio.py` 的 sha 与 t4 一致（未改测试）；`studio_runtime.py`、docs 等另 7 个文件 sha 也一致 → 无回退。
- 状态结论：t7 修复只删了 1 列投影 + 增 1 个静态断言，不触达 DATA/字段/枚举/SCOPES/TITLES。

## 5. 未验证项、风险与观察

1. **2 个 PostgreSQL 用例仍 SKIPPED**：`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`
   （`_pg_support.py:26` 要求 `APP_ENV=test` + `TEST_DATABASE_URL`）。→ 4 条新 QUERY **仍未在真实 PostgreSQL 执行**；
   本轮补的 `alias.column`→model columns 全量静态断言只证明「列存在」，不证明 SQL 语法/类型/函数在 PG 上可执行。
   这是本轮最大残余未验证项（也是 F-01 当时的盲区）。有 PG 环境时请复跑这 2 个用例。
2. **无真实 HTTP / 无 DB 实测 / 无浏览器 E2E**：未调 `GET /api/business-rules/notification-studio` 实发 HTTP；未连数据库/生产；未跑浏览器。
3. **D-06 只读库前提未确认**：`NEW_PRODUCTS_READ_DATABASE_URL` 若生产单独配独立只读连接、`studio_runtime.collect` 用主 session，
   能否读 `biz_new_product_*_current` 属环境/负责人确认（t1 §9.1 D-06 / t2 §5.6 E-01）。
4. **未做真实 collect 执行**：只做模块 import/静态 SQL 文本与 metadata 检查，未跑 `scoped_source`/`collect` 实际查询。
5. **非阻断观察**：`query_column_reference_issues()` 对未知 alias 静默忽略（见 §2.2）；本轮 0 未知 alias，不影响 PASS。
6. 其余未验证项承 t4 §6.1（未全量跑其它测试目录、未逐字审全文语义等）。

## 6. t9 验收标准逐条判定

| # | t9 验收标准 | 结果 | 证据 |
|---|---|---:|---|
| 1 | 读取 t7 的 diff：确认只从 QUERIES['products_launch_tracking'] 删除 t.data_coverage_json 并保留 t.data_status；新增静态断言 query_column_reference_issues() 存在并返回 0（81 refs 0 missing）。 | **PASS** | §2：删 1 列保留 data_status（0 次/1 次）、逐字节重建 == 旧 e6b820…；`query_column_reference_issues()` 存在并 == {}；独立 alias.column 16/13/26/26=81、0 missing、0 unknown；负控可抓回旧列 |
| 2 | 对 t7 后当前字节复跑 t4 的 5 条验证命令（pytest 18/2、ruff、vitest 8、build）并独立核对 35 字段/12 页/159 不变；记录当前文件 sha256。 | **PASS** | §3：5 条命令全 exit 0（18 passed 2 skipped in 1.03s 等）；§4：12 页/159/35 未变、106+26 静态检查 0 FAIL；§1.2：9 个当前 SHA256 == t9 snapshot（studio_sources 188908… 29628） |
| 3 | 写 docs/delivery/notification-studio-four-groups-coverage-verification-r2.md：对当前字节 PASS/FAIL、命令证据、未验证项；这是 t4 旧 verdict 失效后的现字节重验。 | **PASS** | 本文件 NSC-FG-VER-002 §0 结论 PASS；§3 命令证据、§5 未验证项；顶部说明 t4 旧 verdict 只覆盖 e6b820 旧字节、已失效，本报告绑定 t9 snapshot 当前字节；本轮仅新增本文件 |

**总体：当前字节 PASS（round 2 现字节复验）。无 FAIL，无新阻断缺陷。** 建议 captain 据此集成；有 PG 环境时请复跑 §5 第 1 条的 2 个 skipped 用例。
