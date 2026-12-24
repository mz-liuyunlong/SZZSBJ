# 通知规则字段覆盖独立验证报告

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FC-VER-001 |
| 任务 | t4 — 通知规则字段覆盖：独立验证（逐条 AC + 复跑证据） |
| 团队 | notification-studio-field-coverage |
| 作者 | verifier（独立验证） |
| 日期 | 2026-12-24 |
| 验证对象 | t3 实现（`docs/delivery/notification-studio-field-coverage-implementation.md`）对照 t1 需求（`docs/delivery/notification-studio-field-coverage-requirements.md`，NSC-FC-REQ-001） |
| 验证结论 | **PASS** — 3 条验收标准全部通过；逐条 AC 无 FAIL；未验证项见 §6 |

## 0. 结论摘要

- **独立复跑全部通过**：backend `test_studio.py` **13 passed, 2 skipped**（exit 0）；ruff check / format 通过；
  frontend `NotificationStudio.test.tsx` **4 passed (4)**；`npm run build` exit 0。
- **独立字段覆盖对照通过**：`studio_sources.DATA` 56 → 124，逐页 `[15, 9, 16, 30, 24, 4, 10, 16]`；
  从 t1 §3.1 台账解析出的 **68 个应新增字段** 与 DATA 实际新增集合逐页完全相等（缺 0、多 0）；
  旧 56 字段的顺序与 metadata 未变；`warehouse_inventory_alert` 与 Listing 同键同 metadata（16=16）；WFS 未动（4）。
- **独立 evaluate / render / validate 抽查通过**：t1 §4.2 AC-01~AC-14 全部 PASS（27 条期望断言 0 失败）；
  未知字段仍 `invalid page field`；非法 choices / numeric / messageFields / body 变量均被拒。
- **未发现阻断性缺陷**。2 条非阻断观察见 §6.1（t1 `review_count` 的运算符文本矛盾；`Parameter.initial`
  类型由 `int` 放宽为 `int | float`）。
- 本轮验证**未修改任何实现文件**（`backend/`、`frontend/`、`old-system/` 均未触碰），只写本报告
  `docs/delivery/notification-studio-field-coverage-verification.md`。

## 1. 验证范围、方法与证据基线

- 精读 t1 需求规格全文（769 行）与 t3 实现报告（128 行），并读实际改动：`git diff` 的
  `studio_sources.py` / `test_studio.py` / `NotificationStudio.tsx` / 三份文档、新测试文件
  `frontend/src/pages/settings/NotificationStudio.test.tsx`。
- 不信任实现者自述：下列数字来自**本轮实际执行的命令输出**与**自写分析脚本**对 `DATA`/`QUERIES` 对象的读取。
- 证据基线：`git HEAD 232f970c`，工作区含 t1/t2/t3 未提交产物。t3 归属按 mtime（00:35:25–00:38:39）与内容确认，
  见 §5.1 的边界说明。
- 自写脚本临时位于 `%TEMP%`（`verify_field_coverage.py`、`verify_evaluate_spot.py`、
  `verify_projection_aliases.py`、`verify_source_columns.py`），不写入仓库。
- 方法：① 从 git HEAD 导出的旧 `studio_sources` 与当前对象做 diff（旧 56 键/元数据）；② 用解析器从 t1 §3.1
  台账表格（60 行）+ §3.1.8 散文（M-INV-01…08 共 8 键）提取应新增字段并逐页比集合；③ 自写 SELECT-list
  解析器核对每个 DATA 键都有顶层投影别名；④ 自写 Spec/evaluate/render 断言（不调用实现者的测试函数，仅用公开 API）。

## 2. 实际复跑结果（独立执行，非照抄）

命令均在 `<repo-root>` 下执行。本机 PowerShell 执行策略阻止 `npx.ps1`，故用等价的
`npx.cmd` / `npm.cmd`（与实现报告一致）。

| # | 命令 | exit | 实际输出摘要 | 判定 |
|---|---|---:|---|---|
| 1 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | 0 | `.ss............ [100%]` / **`13 passed, 2 skipped in 1.05s`** | PASS |
| 2 | `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `All checks passed!` | PASS |
| 3 | `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | 0 | `14 files already formatted` | PASS |
| 4 | `cd frontend && npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx --reporter=verbose` | 0 | `Test Files 1 passed (1)` / **`Tests 4 passed (4)`**，4 个用例逐条 ✓，4.75s | PASS |
| 5 | `cd frontend && npm.cmd run build` | 0 | `tsc -b && vite build`；`11245 modules transformed`；`✓ built in 1.32s`；仅既有 chunk >500kB warning | PASS |

补充（非合同必需，增强回归信心）：

- `cd backend && pytest tests/modules/notification_rules -q --ignore=…test_metric_catalog_router.py --ignore=…test_metric_rule_api_postgresql.py`
  → **64 passed, 42 skipped** in 3.76s（exit 0）。
- `cd frontend && npx.cmd vitest run src/pages/settings -q` → **10 files / 53 passed**（exit 0）。
- `cd frontend && npx.cmd eslint src/pages/settings/NotificationStudio.tsx src/pages/settings/NotificationStudio.test.tsx` → exit 0，无输出（无 lint 错）。

复跑细节：

- `pytest -v` 显示 15 个 test item：6 个新增 `test_field_coverage_*` 全部 PASSED；2 个 SKIPPED 为
  `test_studio_pg`、`test_actual_model_projections_and_empty_rollback`。`git show HEAD:…test_studio.py`
  的 `def test_` 数＝9 → 当前 15（新增 6 个函数，既有函数未删）。基线 7 passed/2 skipped 与报告一致。
- 整目录 `pytest tests/modules/notification_rules` 直接收集会因 Windows 无 `fcntl`（`app/integrations/walmart/scan_recovery.py`，与本次无关）
  在 2 个 metric 文件 collection error；这是环境限制，非 t3 引入（见 §6.2）。
- vitest 的 stderr 有 jsdom `getComputedStyle() pseudo-elements` Not implemented 告警，属测试环境噪声，不影响 exit 0。
- npm build 有 chunk 体积 warning（6,355.03 kB），与既有基线一致，非错误。

## 3. 独立字段覆盖对照

### 3.1 总量与逐页（t1 §2.9「本轮后可选数」对照）

| 页面 key | t1 本轮后可选 | `len(DATA[k])` 实测 | t1 本轮补 | 实际新增 | 一致 |
|---|---:|---:|---:|---:|:---:|
| pmc_purchase_board | 15 | 15 | 7 | 7 | ✓ |
| data_center_task_center | 9 | 9 | 1 | 1 | ✓ |
| products_listing_management | 16 | 16 | 8 | 8 | ✓ |
| sales_daily_sales | 30 | 30 | 23 | 23 | ✓ |
| sales_order_profit | 24 | 24 | 16 | 16 | ✓ |
| warehouse_wfs_fee_alert | 4 | 4 | 0 | 0 | ✓ |
| products_product_management | 10 | 10 | 3 | 3 | ✓ |
| warehouse_inventory_alert | 16 | 16 | 10 | 10 | ✓ |
| **合计** | **124** | **124** | **68** | **68** | ✓ |

- 旧 `HEAD` 快照：`[8, 8, 8, 7, 8, 4, 7, 6]` = 56；当前 `[15, 9, 16, 30, 24, 4, 10, 16]` = 124。
- 逐页实际新增集合 == t1 §3.1 台账解析集合（`missing_vs_ledger=[]`，`extra_vs_ledger=[]`）；无删除（removed=[]），
  每页旧 56 键前缀顺序完全保持（`old prefix intact=True`）。
- 台账解析：§3.1 表 60 行（含修复转义的 M-LST-08 行）+ §3.1.8 散文 8 个 M-INV-01…08 键 = **68**；
  实际新增逐页 7/1/8/23/16/0/3/10 = 68。**无未授权新增字段，也无所要求字段缺失**。
- 同页 label 唯一性：8 页均无重复（0 页有重复 label）。

### 3.2 投影与来源核对（QUERIES）

- 独立 SELECT-list 解析（考虑括号/单引号顶层逗号）得出每页顶层别名集合；`DATA[k]` 中**没有任何键缺投影别名**（missing=[]）。
  额外别名只有既有帮助列 `obj/label/observed/admitted/local_sku/store_id/store_name/owner_name/owner_uid` 等，无 DATA 字段缺项。
- 无 `select *`；JOIN 数 1→1、FROM 数 9→9（相对 HEAD 无新增表/join）。
- 派生列表达式与 t1 §3.1 口径抽查一致，例如：`round(progress_ratio*100) AS progress_percent`；
  `round(return_rate_30d*100,2) AS return_rate_30d`；`round(ad_ratio*100,2) AS ad_ratio`；
  `round(gross_margin*100,2) AS gross_margin`；`round(roi*100,2) AS roi`（daily）；order 的 `roi` 按页面原值不乘 100；
  `sales_amount - gross_profit_amount AS total_cost_amount`；`gross_profit_amount / nullif(order_count,0) AS average_profit_per_order`；
  `sales_amount / nullif(sales_qty,0) AS average_price`（daily/order 同式）。
- 从 t1 §3.1「数据来源列」抽出的 44 个源列名 token 在 `backend/app` 源码文本中全部能找到（0 缺失），说明来源不是凭空造键。
- 枚举 choices 抽查：`lifecycle_status` 9 个值与 `listingLifecycleOptions` 完全一致；`buybox_status` 覆盖
  `normalizeBuyBoxStatus` 的显示值且 `enum_ci` 增加大小写不敏感键（t1 要求“原值大小写不敏感”）；
  `cost_status` 的 complete/partial/missing → 已完成/部分缺失/待补齐；`product_grade` A/B/C/exception → A级/B级/C级/异常。

### 3.3 metadata 对照（t1 §3.1 的 label/unit/sample/initial/op）

- 对 68 条可解析台账行逐项比对 `(label, unit, sample, initial, op)`：**67/68 完全一致**；唯一差异是
  `warehouse_inventory_alert.review_count` 的 `op`：t1 §3.1 表写「小于」，实际（及 LISTING 既有值）是「大于」——
  见 §6.1，按 R-04/R-08 判为符合，不算 FAIL。
- `unit` 的「—」按空串比对（t1 表对枚举字段写 —，DATA 是 `""`）。
- 既有 56 字段 metadata：`model_dump` 与 HEAD 全等（changed count 0）→ 旧字段未被改。
- `warehouse_inventory_alert == products_listing_management`：键集合相等且 16 个字段 metadata 全等；
  `average_rating` label=平均评分、`review_count` label=评论数。`warehouse_wfs_fee_alert` 与 HEAD 逐字段 `model_dump` 全等（4 字段，未动）。

## 4. 逐条 AC（t1 §4.2 AC-01…AC-14）独立结果

自写 `verify_evaluate_spot.py` 构造 `Spec.model_validate(...)` 后直接调 `evaluate`；**27 条期望断言 0 失败**。

| AC | 页面 / 新字段 | 条件 | 独立结果 |
|---|---|---|---:|
| AC-01 | pmc_purchase_board / purchase_cycle_days | 大于 7 | ✓ 8→True，3→False，{}→None |
| AC-02 | pmc_purchase_board / sku_cycle_unstable | 属于 ["是"] | ✓ true→True，false→False |
| AC-03 | pmc_purchase_board / progress_percent | 小于 50 | ✓ 40→True，60→False |
| AC-04 | data_center_task_center / trigger_type | 属于 ["自动"] | ✓ schedule→True，manual→False |
| AC-05 | products_listing_management / sale_price_amount | 小于 15 | ✓ 12→True，20→False |
| AC-06 | products_listing_management / lifecycle_status | 属于 ["稳定期"] | ✓ 稳定期→True，测品期→False |
| AC-07 | sales_daily_sales / ad_spend_amount | 大于 100 | ✓ 150→True，20→False |
| AC-08 | sales_daily_sales / return_rate_30d | 大于 20 | ✓ 25→True，5→False |
| AC-09 | sales_order_profit / gross_margin | 小于 10 | ✓ 5→True，15→False |
| AC-10 | sales_order_profit / cost_status | 属于 ["待补齐"] | ✓ missing→True，complete→False |
| AC-11 | products_product_management / daily_storage_fee_per_unit_usd | 大于 1 | ✓ 2→True，0.5→False |
| AC-12 | warehouse_inventory_alert / average_rating | 小于 4 | ✓ 3→True，4.5→False |
| AC-13 | warehouse_wfs_fee_alert / status（既有基线） | 属于 ["差异"] | ✓ diff→True，ok→False |
| AC-14 | 任意页 / not_a_field | — | ✓ `ValueError: invalid page field` |

补充独立负例（全部被拒，均为 ValueError）：非法 choices（lifecycle_status 属于 ["未知"] → invalid choices）、
数值用枚举运算符（ad_spend_amount 属于 15 → invalid numeric condition）、messageFields 未知键（invalid message fields）、
body 未知变量（invalid message variable）。正例：`messageFields=["strike_price_amount"]` 与 body `{划线价} {页面}` 通过；
`render` 输出 `示例记录 · 划线价：12USD\n12USD Listing管理`；缺值显示「暂无数据」；枚举按显示值渲染
（`L · 生命周期：稳定期\n稳定期`）；对数值条件 `evaluate` 对 bool→None、Decimal 150→True、None→None。

## 5. R-01…R-15 逐条核对

| 编号 | 判定 | 独立证据（摘要） |
|---|---|---:|
| R-01 | PASS | §3.1 表：56→124；逐页 15/9/16/30/24/4/10/16；新增键集合 = t1 §3.1 68 条（缺0/多0）；旧 56 metadata 不变 |
| R-02 | PASS | §3.2：每 DATA 键有 SELECT 顶层别名（缺0）；无 SELECT *；JOIN 1→1、FROM 9→9；派生式与 §3.1 一致 |
| R-03 | PASS | §3.3：67/68 metadata 一致；choices 抽查一致；同页 label 无重复；唯一 review_count op 见 §6.1（按 R-04/R-08 不算 FAIL） |
| R-04 | PASS | 旧 56 键/顺序/metadata 全等；新键追加在旧前缀之后；8 个 DATA/QUERIES key 同序相等、len=8 |
| R-05 | PASS | 正例接受新字段、messageFields、body 新 label；未知 page field / invalid choices / invalid numeric condition 仍拒 |
| R-06 | PASS | AC-01~AC-12 全过；{}→None；bool/None→None；Decimal→可比；无 KeyError |
| R-07 | PASS | `render` 带 unit 与枚举显示值、缺值「暂无数据」；messageFields 新键 / body 新 label 通过 |
| R-08 | PASS | `set(DATA[INVENTORY])==set(DATA[LISTING])` 16=16；逐字段 `model_dump` 全等；average_rating/review_count label 正确 |
| R-09 | PASS | 见 `NotificationStudio.tsx` 仅加 `showSearch`、`optionFilterProp="label"` 两行；fields(k) 来源未改；vitest 4 passed |
| R-10 | PASS | `test_studio.py` 13 passed/2 skipped（基线 7/2，新增 6 个字段覆盖用例）；NotificationStudio.test.tsx 4 passed |
| R-11 | PASS | docs/api/notification-studio.md、docs/data-sources/decisions/notification-studio.md、frontend/public/help/notification-studio.html、implementation.md 的 diff 均见字段覆盖/搜索/示例 |
| R-12 | PASS | decision 第 6 行有「待重审」并指向 2026-12-24 条；WFS 4 字段与 HEAD 全等、0 新增 |
| R-13 | PASS | t3 归属文件 ⊆ §5.1 白名单（§5.1 边界核对）；`git diff old-system` 0 行；无 alembic/.env；studio_api.py / studio_runtime.py / notificationStudio.ts 无 diff |
| R-14 | PASS | 未改 `Condition.value`/`OPS`/evaluate 的分类；§3.2 不纳入字段无一条出现在新增集合（集合=台账即 §3.1） |
| R-15 | PASS | 实现报告含 Done/Files changed/Commands run/Tests run/Context/Risk check/Acceptance checklist/Next step 与 §2.9 前/后计数 |

### 5.1 边界核对（按 mtime 归因）

t3 归属的改动文件共 8 个，全部在 t1 §5.1 白名单：

- `backend/app/modules/notification_rules/studio_sources.py`（00:38:13）
- `backend/tests/modules/notification_rules/test_studio.py`（00:38:15）
- `frontend/src/pages/settings/NotificationStudio.tsx`（00:35:25）
- `frontend/src/pages/settings/NotificationStudio.test.tsx`（00:36:31，新）
- `docs/api/notification-studio.md`（00:36:49）
- `docs/data-sources/decisions/notification-studio.md`（00:36:53）
- `frontend/public/help/notification-studio.html`（00:36:55）
- `docs/delivery/notification-studio-field-coverage-implementation.md`（00:38:39，新）

工作区另有 5 个早于 t3 的既有未提交改动（`.gitignore` 12-21、`backend/app/main.py` 12-21、
`docs/business-rules/navigation-spec.md` 12-23、`frontend/src/config/navigation.ts` 12-23、
`frontend/src/layouts/components/secondaryMenuItems.test.tsx` 12-23；内容为菜单合并等，与字段覆盖无关），
**不是 t3 的产物**，不能把全局 `git diff --name-only` 全量判为 t3 触碰；按 mtime/内容归因后 t3 改动合规。
`docs/delivery/notification-studio-field-coverage-requirements.md` 是 t1、`docs/design/notification-cross-page-alert-proposal.md` 是 t2，均非 t3。
`git status --short -- old-system backend/alembic .env*` 为空；`git diff -- old-system` 0 行。

## 6. 未验证项、风险与观察

### 6.1 非阻断观察 / 需求文本小瑕疵

1. **t1 §3.1 M-INV-10 `review_count` 的「建议运算符 小于」与 R-04（既有 56 字段 metadata 不变）/ R-08（INVENTORY 与
   LISTING 同键同 metadata）自相矛盾**。既有 LISTING 的 `review_count` 是 `num("评论数","条",24,20)` 默认
   `op="大于"`；t3 保留「大于」、在实现报告 54–58 行说明，按 **R-04/R-08 兼容性优先**判为**符合**（不判 FAIL）。
   建议后续修订 t1 文本（改「小于」→「大于」）。

2. **`Parameter.initial: int → int | float` 类型放宽**（studio_sources.py:20）。t1 §5.1 写「无其它行为」，严格读这是
   一处超出「DATA/QUERIES/前端两行」的字面范围；但 t1 §3.1 给 M-DAY-19 `storage_fee_unit_amount` 与 M-PRD-02
   `daily_storage_fee_per_unit_usd` 的初值是 0.4（float），原 `initial: int` 在 `strict=True` 下不能承载，必须放宽。
   既有 56 条全为 int，`model_dump` 未变；属低风险必要适配。**判 PASS，提示评审知悉**。
3. `enum_ci` 对 `buybox_status` 的 choices 增加小写键（如 `lost`）— 对应 t1「原值大小写不敏感」的口径，属合理适配，非问题。
4. `test_studio_pg` 的手写 DDL 新增新列（只为让 PG 用例可跑，不改断言）；`test_studio.py` 只 +6 用例，无旧断言改删。

### 6.2 未验证项

- **2 个 PostgreSQL 用例 SKIPPED**：`test_studio_pg`、`test_actual_model_projections_and_empty_rollback`（无
  `APP_ENV=test` + `TEST_DATABASE_URL` 即 skip，`_pg_support.py:26` 基线逻辑）。→ 新增 **QUERIES 的 SELECT 未在
  真 Postgres 执行**；SQL 语法/列名/类型只做了静态核对（SELECT 别名解析、源列名 token 全在、派生式文本）。
  这是本轮最大未验证项，**风险**：PG 运行期（类型/函数/列存在）错误之前可能未被发现。建议有 PG 环境时复跑这 2 个用例。
- **无真实 HTTP 接口回放**：`GET /api/business-rules/notification-studio` 的 `pages=DATA` 只读 `studio_api.py:188-189`
  未改 + 直接 import `DATA` 验证，未实发请求。前端未做浏览器 E2E（`frontend/e2e` 未动，本轮未要求）。
- 未做全量仓库测试：`pytest tests/modules/notification_rules` 整目录在 Windows 因 `fcntl`（`app/integrations/walmart/scan_recovery.py`）
  2 个文件 collection error；排除这 2 个文件后 64 passed/42 skipped（补充跑）。该 error 与 t3 无关；不计 FAIL。
- 未逐字审全量文档的语义正确性（只核 diff 关键句存在）；未复核 t1 §3.2 每个「不纳入」理由（本轮只看字段集合是否一致）。

### 6.3 残余风险（低）

- 若使用方依赖 t1 的 sample/initial 作为业务阈值 → 报告已声明它们只是 UI 合成演示值（D-03），非业务承诺；不属代码缺陷。
- WFS 页仍 0 新增、库存预警无自有组件（D-01/D-02）是 t1 已明示的诚实缺口，不属本轮缺陷。
- 新 `initial` 浮点字段只影响序列化数字——已验证前端 `Parameter` 类型接受 number；无 migration。

## 7. 验证判定

| 验收标准（t4） | 结果 | 证据 |
|---|:---:|---|
| 独立复跑后端 test_studio exit 0 并记录 passed/skipped；前端 vitest 与 npm run build 同样复跑 | **PASS** | §2：13 passed / 2 skipped exit0；4 passed (4)；build exit0 |
| 逐页对照 t1 矩阵：8 页 pages[k] 可选集合满足 t1 应支持集；抽查 evaluate/render；未知字段仍被拒 | **PASS** | §3 逐页 124=124、68=68；§4 27 断言 + AC-14 invalid page field |
| 本报告含实际命令输出摘要、逐条 AC PASS/FAIL、未验证项；不照抄实现者，不改实现文件 | **PASS** | 本文件 §2/§4/§6；`git diff` 本报告是唯一新增的验证交付、未改 backend/frontend/old-system |

**总体：PASS。无 FAIL，无阻断项。** 建议 t5 评审/ captain 集成；集成前如需最高置信度，请在有 PG 的环境复跑
§6.2 的 2 个 skipped 用例。
