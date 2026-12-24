# 通知规则字段覆盖实现报告

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FC-IMPL-001 |
| 任务 | t3 — 通知规则字段覆盖：实现（字段目录 + 查询投影 + 前端可用性 + 测试） |
| 团队 | notification-studio-field-coverage |
| 作者 | implementer（实现工程师：后端 + 前端） |
| 日期 | 2026-12-24 |
| 状态 | 实现完成，待独立验证与评审（verdict 由 t4/t5 出具，实现方不自评） |

本报告对应需求规格 `docs/delivery/notification-studio-field-coverage-requirements.md`（NSC-FC-REQ-001）的 R-01 ~ R-15。

## Done

- 按 §3.1 的 68 条新增字段（PMC 7、TASK 1、LISTING 8、DAILY 23、ORDER 16、PRODUCT 3、INVENTORY 10）补进 `studio_sources.DATA`，`DATA` 56 → 124（PMC 15、TASK 9、LISTING 16、DAILY 30、ORDER 24、WFS 4、PRODUCT 10、INVENTORY 16）。
- 同页同源补 `QUERIES` 的 SELECT 投影（既有列的直选，`average_price` / `ad_ratio` / `total_ad_spend_amount` / `total_cost_amount` / `average_profit_per_order` / `progress_percent` / `return_rate_30d` / `gross_margin` / `roi` 等同表算式派生），不加表、不加 join、不加迁移。
- 修复 `warehouse_inventory_alert` 的 `DATA[LISTING].copy()` 时点缺陷：`DATA[INVENTORY]` 与 `DATA[LISTING]` 同键同 metadata（16=16），含 `average_rating`（平均评分）与 `review_count`（评论数）。
- 前端只改「条件字段」Select：加 `showSearch` 与 `optionFilterProp="label"`（保留 `aria-label="条件字段"`）；字段来源 `fields(k)=Object.keys(data.pages[k])` 等未改。
- 补后端 `test_studio.py` 的 catalog/evaluate/validation/query 用例，新增 `frontend/src/pages/settings/NotificationStudio.test.tsx`（4 用例）。
- 按 t1 §5.2 更新 `docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`。

## 覆盖计数（t1 §2.9 前 / 后）

| 页面 key | 列目录列数 | 当前可直接选 | 部分 | 缺失列 | 本轮补 | 本轮后可选（原 DATA 数 + 新增） |
|---|---:|---:|---:|---:|---:|---:|
| pmc_purchase_board | 19 | 3 | 1 | 15 | 7 | 15（8 + 7） |
| data_center_task_center（运行记录） | 8 | 1 | 1 | 6 | 1 | 9（8 + 1） |
| products_listing_management | 36 | 5 | 0 | 31 | 8 | 16（8 + 8） |
| sales_daily_sales | 38 | 5 | 0 | 33 | 23 | 30（7 + 23） |
| sales_order_profit | 36 | 6 | 0 | 30 | 16 | 24（8 + 16） |
| warehouse_wfs_fee_alert | 22 | 0 | 0 | 22 | 0 | 4（4 + 0） |
| products_product_management | 14 | 2 | 0 | 12 | 3 | 10（7 + 3） |
| warehouse_inventory_alert（同 Listing 口径） | 36 | 3 | 0 | 33 | 10 | 16（6 + 10） |
| **合计** | **209** | **25** | **2** | **182** | **68** | **124（56 + 68）** |

实现后逐页 `len(DATA[k])`：`[15, 9, 16, 30, 24, 4, 10, 16]`，合计 124；`set(DATA) == set(QUERIES)`、`len(DATA) == 8`；8 页同页 `label` 无重复。既有 56 个键全部保持原相对顺序与 metadata（新键追加在各页原 dict 之后；`draft()` 的 `fields(key).slice(0,2)` 默认条件不变）。

## Files changed

| 文件 | 改动 |
|---|---|
| `backend/app/modules/notification_rules/studio_sources.py` | DATA 新增 68 条；QUERIES 补齐 SELECT 投影/派生；`Parameter.initial: int → int \| float`（承载 t1 的 0.4 初值）；`enum_map` / `enum_ci` helper；`DATA[INVENTORY]` 在 LISTING 完整字段后 copy（修 R-08） |
| `backend/tests/modules/notification_rules/test_studio.py` | 新增 6 个字段覆盖用例（catalog 计数/顺序、metadata、enum choices、evaluate AC、validate/render、query projections）；`test_studio_pg` 的 `dws_purchase_board` 手写 DDL 补新列（原逻辑断言未改） |
| `frontend/src/pages/settings/NotificationStudio.tsx` | 只给「条件字段」Select 加 `showSearch`、`optionFilterProp="label"`（2 行） |
| `frontend/src/pages/settings/NotificationStudio.test.tsx`（新） | 4 个 vitest：条件字段 options 含新字段且旧字段仍在；showSearch 按 label 过滤；每日销售输入「广告」筛到「广告费」；消息展示字段 options 含新字段 |
| `docs/api/notification-studio.md` | 字段目录以 GET `data.pages[k]` 为准/前端不硬编码；新增「字段覆盖（2026-12-24）」段；`{采购交期}` 示例 |
| `docs/data-sources/decisions/notification-studio.md` | 2026-12-24 字段覆盖条目（8 页新增 key 摘要、同源无新表无迁移、WFS 0）；第 6 行 WFS 表述标注「待重审」（R-12） |
| `frontend/public/help/notification-studio.html` | 创建规则第 2 条加「条件字段下拉已覆盖该页面列表支持的字段，可输入中文名搜索筛选」 |
| `docs/delivery/notification-studio-field-coverage-implementation.md`（新） | 本报告 |

未改：`old-system/`、`backend/alembic/`、`.env*`、`backend/app/modules/notification_rules/studio_api.py`、`studio_runtime.py`、`frontend/src/config/navigation.ts`、`frontend/src/api/notificationStudio.ts`、其它无关模块。工作区原有未提交改动（.gitignore、main.py、navigation-spec.md、navigation.ts、secondaryMenuItems.test.tsx 等）不是本任务产物，未触碰。

### 与 t1 的差异说明 / 裁决

1. `Parameter.initial` 原为 `int = 0`，t1 的 §3.1 给 M-DAY-19 `storage_fee_unit_amount` 与 M-PRD-02 `daily_storage_fee_per_unit_usd` 的初值是 0.4（浮点）。为忠实照抄初值，把 `initial` 的注解放宽为 `int | float`（既有整数字段行为不变，`Parameter` 序列化仍是数字）。
2. t1 §3.1 的 M-INV-10 `review_count` 建议运算符写「小于」，但既有 LISTING 的 `review_count` metadata 是 `num("评论数","条",24,20)` 默认 `op="大于"`；R-04 要求既有 56 个字段 metadata 不变、R-08 要求 INVENTORY 与 LISTING 同键同 metadata。因此保留 `op="大于"`（同键同 metadata 优先于建议默认值），未改既有 LISTING 字段。
3. 若 §3.1「建议运算符」与既有字段冲突，一律按 R-04/R-08 的兼容性优先。

## Commands run

Windows PowerShell 下 `npx.ps1` 被 ExecutionPolicy 阻止，使用等价的 `npx.cmd` / `npm.cmd` 调用；命令语意与合同一致。

| 命令 | 结果 |
|---|---|
| `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | exit 0 — `13 passed, 2 skipped in 1.08s`（基线 7 passed / 2 skipped，新增 6 个用例） |
| `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | exit 0 — `All checks passed!` |
| `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | exit 0 — `14 files already formatted` |
| `cd frontend && npx vitest run src/pages/settings/NotificationStudio.test.tsx` | exit 0 — `Test Files 1 passed (1)`, `Tests 4 passed (4)` |
| `cd frontend && npm run build` | exit 0 — `tsc -b && vite build` 成功（`✓ built in 1.32s`；只有既有 chunk 体积 warning） |

## Tests run

- 后端新增：`test_field_coverage_catalog_counts_and_order`、`test_field_coverage_metadata_matches_spec`、`test_field_coverage_enum_choices`、`test_field_coverage_evaluate_examples`、`test_field_coverage_validation_and_render`、`test_field_coverage_query_projections`。
  - AC-01 ~ AC-12 全部逐条断言 True/False/None；AC-14 `not_a_field` 抛 `ValueError: invalid page field`；`validate_config` 接受新字段的新枚举值、`messageFields` 新键、正文新 label，非法 choices/numeric/message field/variable 仍抛。
  - 覆盖 68 条新增的 label/unit/sample/initial/op 与枚举 choices；覆盖每一页的新增 key、计数与旧键前缀顺序。
- 前端新增 4 个用例（`NotificationStudio.test.tsx`）：条件字段 options 含新增字段并保留旧字段；showSearch 按中文 label 过滤；每日销售页输入「广告」能筛到「广告费」；消息展示字段 options 也含新增字段。
- 既有 `test_studio.py` 的 7 passed / 2 skipped 原基线保持（未改任何既有断言）。
- **未执行/未验证**：`test_studio_pg` 与 `test_actual_model_projections_and_empty_rollback` 两个 PostgreSQL 用例因本机无 `APP_ENV=test` + `TEST_DATABASE_URL` 按基线 SKIP（`_pg_support.py:26`），未实测；已按模型列校对新 SELECT 的列名/类型，并在该文件手写 DDL 补新列，供有环境时复跑。未发真实接口/未连生产/未发消息。

## Context / docs checked

- `docs/delivery/notification-studio-field-coverage-requirements.md`（NSC-FC-REQ-001，R-01~R-15 / §2.9 / §3.1 / §4.2）
- `backend/app/modules/notification_rules/studio_sources.py`（原 DATA/QUERIES/`Spec.validate_config`/`evaluate`）
- `backend/app/modules/notification_rules/studio_api.py:188-189`（pages=DATA 原样返回）、`studio_runtime.py`（`render`/`TITLES`/`scoped_source`）
- `frontend/src/pages/settings/NotificationStudio.tsx:413`（fields）、`:1352-1360`（条件字段 Select）、`:1568-1581`（消息展示字段）
- 模型列：`data_pages/models.py`（DailySalesItemDayMart / OrderProfitSkuDayMart / ListingManagementCurrentMart）、`pmc_purchase/gate3_models.py`（DwsPurchaseBoard）、`integration_sync/models.py`（IntegrationSyncRun）、`product_management/models.py`（ProductManagementPricingCurrent）
- 页面列/字段映射：`listingManagementData.ts`、`listingManagementApi.ts`（normalizeBuyBoxStatus / listingLifecycleOptions）、`productManagementApi.ts`、`dailySalesApi.ts`、`orderProfitApi.ts`、`purchaseBoard*`
- `docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`
- 未使用外部 Skill / Context7。

## Risk check

- 是否修改 `old-system/`：**否**（未读改/未格式化/未复制）
- 是否连接数据库：**否**（只跑单元测试；2 个 PG 用例 SKIP）
- 是否修改 `.env` / 密钥：**否**
- 是否调用外部 API：**否**
- 是否影响权限：**否**（未动权限模型/接口权限）
- 是否影响数据库迁移：**否**（无 alembic 改动、无新表/新列/索引）
- 是否使用外部 Skill：**否**
- 兼容性：既有 56 个 DATA 键顺序、label/unit/sample/initial/op/choices 未变；`DATA`/`QUERIES` 的 8 个 key 与顺序未变；`studio_api.py`/`studio_runtime.py` 未改；输出协议 `dict[str,dict[str,Parameter]]` 未变。
- 风险点：新增派生列按 §3.1 的 ×100 口径写成 `round(x*100,2)`（`return_rate_30d`、`ad_ratio`、`gross_margin`、`roi`），`progress_percent=round(progress_ratio*100)`；`ORDER roi` 按页面原值（该接口未 ×100）不乘；所有 `nullif(...,0)` 避免除零。新增 `sample/initial/op` 只是 UI 合成示例/默认值，**不是业务阈值**（D-03）；库存预警无自有页面组件，沿用 Listing 同源快照字段（D-02，不宣称新页面）；`warehouse_wfs_fee_alert` 本轮 0 新增，文档已标「待重审」（D-01/R-12）。
- 未验证：无 PostgreSQL 环境复跑两个 SKIP 的集成用例；无真实接口回放（按 t1 §6.2 的口径留给 t4 独立复验）。
- t1 §6.2 的已知不可条件化项（文本/日期/需 monitor）未纳入；未改 `Condition.value`/`OPS` 类型（R-14）。

## Acceptance checklist

- [x] R-01：`DATA` 56→124，逐页 15/9/16/30/24/4/10/16，新增 key 集合 = t1 §3.1 的 68 条，无 §3.1 以外字段
- [x] R-02：`QUERIES` 同页同源补既有列/算式投影，无新表、无 join、无 `SELECT *`；AC 样例可 evaluate
- [x] R-03：68 条 label/unit/sample/initial/op 与 §3.1 一致；枚举 choices 为页面显示值；同页 label 无重复
- [x] R-04：既有 56 键/顺序/metadata 不变；新键追加在每页原 dict 之后；8 个 DATA/QUERIES key 相等且 len 8
- [x] R-05：`Spec.validate_config` 接受新字段/messageFields/正文新 label；未知/非法值仍拒绝
- [x] R-06：evaluate 对新增数值/枚举/派生字段可用；缺失/None → `None`（不冒充 0）
- [x] R-07：`render` / `messageFields` / 正文变量对新字段可用（含 unit 与枚举显示值）
- [x] R-08：`DATA[INVENTORY]` 与 LISTING 同键同 metadata（16=16），含取 average_rating/review_count
- [x] R-09：仅「条件字段」Select 加 `showSearch` / `optionFilterProp="label"`；未改字段来源
- [x] R-10：test_studio.py 新增 6 个用例（13 passed / 2 skipped ≥ 基线）；NotificationStudio.test.tsx 4 passed
- [x] R-11：四份文档已更新（api / decision / help / 本报告）
- [x] R-12：decision 第 6 行 WFS 标注「待重审」；WFS 字段未动
- [x] R-13：改动 ⊆ §5.1 白名单；未改 old-system / alembic / .env / studio_api.py / studio_runtime.py / navigation.ts / notificationStudio.ts
- [x] R-14：未扩 Spec 类型/OPS；未把无来源字段硬塞 DATA
- [x] R-15：本报告含 Done / Files changed / Commands run / Tests run / Context / Risk check / Acceptance / Next step 及 §2.9 前/后计数

## Next step

1. t4 独立验证：复跑上述 pytest / ruff / vitest / npm run build；有 `APP_ENV=test` + `TEST_DATABASE_URL` 时复跑两个 PG 用例。
2. t5 评审：对照 R-01~R-15 与 `git diff --name-only` 白名单做独立评审；通过后由 captain 集成。
3. 未纳入项（WFS 数据源、文本/日期条件类型、跨界面告警）另立需求，不在本轮。
