# 通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖 实现报告

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FG-IMPL-001 |
| 任务 | t3 — 产品/销售/广告/仓库 菜单数据源：实现（DATA/QUERIES/SCOPES/TITLES + 测试 + 文档） |
| 团队 | notification-studio-menu-coverage-four-groups |
| 作者 | implementer（实现工程师：后端数据源注册 + 前端） |
| 日期 | 2026-12-24 |
| 状态 | 实现完成，待独立验证与评审（verdict 由 t4/t5 出具，实现方不自评） |

本报告对应需求规格 `docs/delivery/notification-studio-four-groups-coverage-requirements.md`（NSC-FG-REQ-001，t1）§3/§7 与数据源决策
`docs/data-sources/decisions/notification-studio-four-groups-decision.md`（NSC-FG-DEC-001，t2）§3/§5。

## Done

- 按 t1 §3 / t2 §3 的**可接入 4 页**清单，在 `studio_sources.DATA` / `QUERIES` / `SCOPES` 与 `studio_runtime.TITLES`
  追加 4 个 page key（追加在既有 8 个 key 之后，保持插入序）：`DATA` 8→12 页、124→159 字段。
  - `ads_sem_campaigns`（SEM 广告活动）6 字段：impressions、clicks、ad_spend、sales、ctr、roas（t1 §3.1 / t2 §3.1）
  - `sales_review_accelerator`（评价加速器）2 字段：reviews_collected、status（t1 §3.2 / t2 §3.2）
  - `products_new_product_analysis`（新品表现）13 字段：score、sales_units、sales_orders、sales_amount_usd、ad_spend_usd、ad_clicks、ad_spend_ratio_pct、acos_pct、profit_usd、profit_margin_pct、roi、returned_units、return_rate_units_pct（t1 §3.3 / t2 §3.3）
  - `products_launch_tracking`（打品跟踪）14 字段：wfs_available_qty、purchase_suggested_qty、purchase_approved_qty、cumulative_sales_units、cumulative_sales_orders、cumulative_sales_amount_usd、cumulative_ad_spend_usd、cumulative_ad_clicks、cumulative_profit_usd、cumulative_roi、cumulative_profit_margin_pct、returned_units、return_rate_units_pct、final_result（t1 §3.4 / t2 §3.4）
  - 合计 6 + 2 + 13 + 14 = **35** 个字段，与 t1 §3.5 / t2 §2.1 的候选字段数一致；未扩字段、未改既有 8 页 124 字段与顺序。
- `studio_runtime.TITLES` 按 DATA 同序追加 4 个中文标题：`ads_sem_campaigns`→「SEM 广告活动」、`sales_review_accelerator`→「评价加速器」、
  `products_new_product_analysis`→「新品表现」、`products_launch_tracking`→「打品跟踪」（t1 R-13）；`zip(DATA, TITLES, strict=True)` 等长（12）不报错。
- `QUERIES` 同页同源补 SELECT 投影（t1 §3 查询所需列、t2 §5.3 硬契约）；三契约列 `obj` / `label` / `observed` 齐备：
  - `ads_sem_campaigns`：`ods_walmart_sem_performance_daily`，`WHERE source_account_ref=:account AND missing_since IS NULL`（t1 §3.1）；
    `obj=jsonb_build_array(store_id,report_date,campaign_id,item_id)::text`，`observed=last_seen_at`，`label=concat_ws(' / ',report_date::text,coalesce(campaign_name,campaign_id),item_id)`；
    `ctr=round(100.0*clicks/nullif(impressions,0),2)`、`roas=round(sales/nullif(ad_spend,0),2)` 是同表同列算式（0 分母→NULL，不 `coalesce(...,0)`）；
    `store_name` 取既有店铺维表 `dim_lingxing_stores`（`data_pages/store_names.py:1-5` 的唯一入口，按 source_account_ref+store_id 取 max(nullif(btrim(store_name),''))）。
  - `sales_review_accelerator`：`ods_walmart_review_accelerator_snapshots`，`WHERE source_account_ref=:account AND date_range='7DAYS'`（t1 §3.2 的 7DAYS 标签约束）；
    `obj=jsonb_build_array(store_id,snapshot_date,item_id)::text`，`observed=synced_at`，`label=concat_ws(' / ',snapshot_date::text,coalesce(sku,item_id),item_id)`；`store_name` 同走 `dim_lingxing_stores`。
  - `products_new_product_analysis`：`biz_new_product_registry r JOIN biz_new_product_performance_current p ON p.registry_id=r.id`，`WHERE r.source_account_ref=:account AND r.is_currently_tagged`；
    `obj=jsonb_build_array(r.store_id,r.item_id)::text`，`observed=p.calculated_at`，`label=concat_ws(' / ',r.store_name,coalesce(r.msku,r.sku,r.item_id))`；`r.sku AS local_sku`。
  - `products_launch_tracking`：`biz_new_product_tracking_current t JOIN biz_new_product_registry r ON r.id=t.registry_id`，`WHERE r.source_account_ref=:account AND r.is_currently_tagged`；
    `obj=jsonb_build_array(r.store_id,r.item_id)::text`，`observed=t.calculated_at`，`label` 同前；`r.sku AS local_sku`。
- `SCOPES` 追加：`ads_sem_campaigns`→`["store"]`、`sales_review_accelerator`→`["store"]`、`products_new_product_analysis`→`["store","sku"]`、`products_launch_tracking`→`["store","sku"]`（t2 §2.1 / §3）。
  只用了既有 `store / sku` scope，`owner` 留待负责人另行确认（t1 §3.1-3.4 的 scope 备注）。
- 字段 metadata 按 t1 §3 台账：`label`/`unit`/`sample`/`initial`/`op` 逐项照抄（`status` 的 choices 为页面显示值 ENROLLED=报名中、COMPLETED=已完成、EXPIRED=已过期、UNENROLLED=已退出、CANCELLED=已取消；
  `final_result` choices = 打品成功 / 打品失败）。`sample`/`initial`/`op` 只是 UI 演示合成值，**不是业务阈值**。同页中文 label 无重复。
- 缺值语义：字段均可 NULL / 分母 0 → SQL NULL → `evaluate` 返回 None → `collect` 记 `MISSING_FACTS`，**没有 `coalesce(...,0)`、不当 0 / 不判 False**；
  SEM 的 `missing_since IS NOT NULL` 行在 QUERY WHERE 就排除（t1 §3.1、R-07）。
- 本轮**未**把 5 个需数据源决策页（products_woocommerce_product_management、products_clearance_center、ads_sem_billing、ads_keyword_library、ads_campaigns）
  与 21 个 ComingSoon 占位页写进 DATA；未编造字段、未硬接（t1 §4/§5、t2 §4/§6）。
- 前端无需改字段清单：`NotificationStudio.tsx:393-398` 的 `groups` = navigation children 按 `data.pages[p.key]` 过滤，`:414` 的 `fields(k)` = `Object.keys(data.pages[k])`；
  `studio_api.py:189` 的 `pages=DATA` 原样返回。新增 page_key 后自动出现在「业务数据源」树并带出新字段（未改 `NotificationStudio.tsx` / `navigation.ts`）。
- 后端测试：更新 `test_catalog` 的 `len(DATA)==8` 断言为 12、`test_field_coverage_catalog_counts_and_order` 的 8 页计数
  `[15,9,16,30,24,4,10,16]`/124 为 12 页 `[15,9,16,30,24,4,10,16,6,2,13,14]`/159（不删既有用例）；新增 5 个用例覆盖新页 catalog/元数据、evaluate AC-01…AC-13、validate/render、QUERY projection、排除页未注册；
  在既有两个 PostgreSQL 用例的模型清单里补新表模型（`LingxingStoreDimension`、`WalmartSemPerformanceDaily`、`ReviewAcceleratorSnapshot`、`NewProductRegistry`、`NewProductPerformanceCurrent`、`NewProductTrackingCurrent`）。
- 前端测试：`NotificationStudio.test.tsx` 的 studio mock 增加 `ads_sem_campaigns` / `products_new_product_analysis` 的 pages+scopes，并新增 2 个用例证明
  新页面由 navigation + data.pages 自动出现并带出字段、未接入页不出现。
- 文档同步：`docs/api/notification-studio.md`（新增「产品 / 销售 / 广告 / 仓库 菜单数据源覆盖（2026-12-24）」节）、
  `docs/data-sources/decisions/notification-studio.md`（追加 2026-12-24 四组覆盖条目）、
  `frontend/public/help/notification-studio.html`（新增 4 页与「业务数据源」自动匹配说明）、本报告。

## 覆盖计数（前后）

| 指标 | 实现前 | 实现后 |
|---|---:|---:|
| `len(DATA)` / `len(QUERIES)` / `len(SCOPES)` / `len(TITLES)` | 8 | 12 |
| DATA 字段合计 | 124 | 159（+35） |
| 四组 36 页中在 DATA | 6 | 10（6 已覆盖 + 4 新增） |
| 未覆盖（需决策 5 + 不适用 21） | 26 | 26（未接） |

逐页字段数（实现后 DATA 顺序）：`[15, 9, 16, 30, 24, 4, 10, 16, 6, 2, 13, 14]`；新增 4 页 = 6+2+13+14 = 35。
（t1 §1.2 的四组 36 页总览：已覆盖 6、可接入 4、需数据源决策 5、不适用 21；本轮只动可接入 4 页。）

## Files changed

| 文件 | 改动 |
|---|---|
| `backend/app/modules/notification_rules/studio_sources.py` | `DATA` 追加 4 页 35 字段；`QUERIES` 追加 4 条 SELECT；`SCOPES` 追加 4 条；仅追加在既有 8 key 之后的 block，未改既有字段/顺序 |
| `backend/app/modules/notification_rules/studio_runtime.py` | `TITLES` 同序追加 4 个中文标题（仅此一处） |
| `backend/tests/modules/notification_rules/test_studio.py` | `test_catalog` 的 `len(DATA)==8`→12；字段覆盖计数断言改 12 页/159 字段；新增 `FOUR_GROUP_FIELD_COVERAGE` / `FOUR_GROUP_EXCLUDED` 与 5 个新用例；PG projection 用例模型清单补 6 个新模型 |
| `frontend/src/pages/settings/NotificationStudio.test.tsx` | studio mock 加 `ads_sem_campaigns` / `products_new_product_analysis` 的 pages 与 scopes；新增 2 个 vitest 用例 |
| `docs/api/notification-studio.md` | 新增「产品 / 销售 / 广告 / 仓库 菜单数据源覆盖（2026-12-24）」节；第 13 行补 4 页 35 字段说明 |
| `docs/data-sources/decisions/notification-studio.md` | 追加 2026-12-24 四组覆盖条目（4 页、35 字段、无新表无迁移、5+21 未接） |
| `frontend/public/help/notification-studio.html` | 条件字段段补 4 个新数据源页面；新增「业务数据源」由导航+pages 自动匹配的说明段 |
| `docs/delivery/notification-studio-four-groups-coverage-implementation.md` | 本报告（新） |

未改：`old-system/`、`backend/alembic/`、`.env`/`.env.*`、`frontend/src/config/navigation.ts`、`studio_api.py`、`NotificationStudio.tsx`、`safeUuid.ts`、其它无关模块；
未改既有 6 个已覆盖页的字段（t1 R-13/R-15）；未改 `evaluate`/`OPS`/`Condition` 类型或 `Studio` 返回协议。
（工作区此前已有的未提交改动不属本任务产物，未触碰。）

### 新增字段来源台账（t1 §3 → 实现）

| page_key | 字段（键→label 单位） | 来源（t1 §3 的列 / 算式，file:line 以 t1 为准） |
|---|---|---|
| `ads_sem_campaigns` | impressions→展示 次；clicks→点击 次；ad_spend→花费 USD；sales→销售额 USD；ctr→点击率 %；roas→ROAS 倍 | `sem_ads/models.py:105-108` 四列 + 同表算式 `100.0*clicks/nullif(impressions,0)`、`sales/nullif(ad_spend,0)`（t1 §3.1） |
| `sales_review_accelerator` | reviews_collected→近7天新增评论 条；status→报名状态 枚举 | `settlement_profit/models.py:331-332`（t1 §3.2）；枚举 `review_accelerator/export.py:19-25` 的 STATUS_TEXT |
| `products_new_product_analysis` | score 自动评分 分；sales_units 销量 件；sales_orders 订单量 单；sales_amount_usd 销售额 USD；ad_spend_usd 广告费 USD；ad_clicks 广告点击 次；ad_spend_ratio_pct 广告占比 %；acos_pct ACOS %；profit_usd 利润 USD；profit_margin_pct 利润率 %；roi ROI %；returned_units 退货数量 件；return_rate_units_pct 退货率 % | `new_products/models.py:202-220`（`biz_new_product_performance_current`，t1 §3.3） |
| `products_launch_tracking` | wfs_available_qty WFS可售库存 件；purchase_suggested_qty 采购建议数量 件；purchase_approved_qty 采购批准数量 件；cumulative_sales_units 累计销量 件；cumulative_sales_orders 累计订单量 单；cumulative_sales_amount_usd 累计销售额 USD；cumulative_ad_spend_usd 累计广告费 USD；cumulative_ad_clicks 累计广告点击 次；cumulative_profit_usd 累计利润 USD；cumulative_roi 累计ROI %；cumulative_profit_margin_pct 累计利润率 %；returned_units 退货数量 件；return_rate_units_pct 退货率 %；final_result 最终结果 枚举 | `new_products/models.py:251-295`（`biz_new_product_tracking_current`，t1 §3.4） |

## Commands run

Windows PowerShell 下 `npx.ps1`/`npm.ps1` 被 ExecutionPolicy 阻止，使用等价的 `npx.cmd` / `npm.cmd` 调用，语义与合同命令一致。

| 命令 | 结果 |
|---|---|
| `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` | exit 0 — `18 passed, 2 skipped`（基线 13 passed / 2 skipped，新增 5 个用例） |
| `cd backend && .venv\Scripts\python.exe -m ruff check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | exit 0 — `All checks passed!` |
| `cd backend && .venv\Scripts\python.exe -m ruff format --check app/modules/notification_rules tests/modules/notification_rules/test_studio.py` | exit 0 — `14 files already formatted` |
| `cd frontend && npx.cmd vitest run src/pages/settings/NotificationStudio.test.tsx src/pages/settings/safeUuid.test.ts` | exit 0 — `Test Files 2 passed (2)`，`Tests 8 passed (8)`（NotificationStudio 6 + safeUuid 2） |
| `cd frontend && npm.cmd run build` | exit 0 — `tsc -b && vite build` 成功，`✓ built in 1.34s`（仅既有 chunk 体积 warning） |

## Tests run

- 后端新增 5 个用例：`test_four_group_new_pages_catalog_order_and_metadata`（DATA 前 8 原序 = OLD_FIELDS、后 4 新 order、35 字段 metadata 全量、枚举 choices、TITLES、SCOPES）、
  `test_four_group_new_pages_evaluate_examples`（t1 §7.2 AC-01…AC-11 + AC-13 的 True/False/None；AC-12 `not_a_field` 抛 `invalid page field`）、
  `test_four_group_new_pages_validation_and_render`（messageFields/body 变量/枚举/数值条件校验、`rt.render` 单位与显示值、sku scope 通过、非法组合拒绝）、
  `test_four_group_new_pages_query_projections`（35 个字段全在 QUERY SELECT、ctr/roas 算式、missing_since、date_range='7DAYS'、dim_lingxing_stores、
  is_currently_tagged、无 `select *`）、`test_four_group_excluded_pages_are_not_registered`（5 需决策 + 21 不适用共 26 页不在 DATA/QUERIES/SCOPES）。
- 更新既有用例的计数断言（`test_catalog` 12；`test_field_coverage_catalog_counts_and_order` 12 页/159 字段；既有 8 页 OLD_FIELDS/FIELD_COVERAGE 断言保持）；
  `test_actual_model_projections_and_empty_rollback` 的建表模型清单补 `LingxingStoreDimension`、`WalmartSemPerformanceDaily`、`ReviewAcceleratorSnapshot`、
  `NewProductRegistry`、`NewProductPerformanceCurrent`、`NewProductTrackingCurrent`（有 PG 环境时可复跑，本地 SKIP）。
- 前端新增 2 个 vitest：`新增数据源页面 SEM 广告活动由 navigation + data.pages 自动显示并带出新字段`、`新增数据源页面新品表现带出 data.pages 字段，未接入的页面不出现`。
  原 4 个字段覆盖用例与 safeUuid 2 个用例保持通过。
- **未执行/未验证**：`test_studio_pg` 与 `test_actual_model_projections_and_empty_rollback` 两个 PostgreSQL 用例因本机无 `APP_ENV=test` + `TEST_DATABASE_URL` 按基线 SKIP（`_pg_support.py:26`）；
  未连数据库/生产、未发消息、未调外部 API。QUERY SQL 按模型列名逐列核对（t1 §3 的「查询所需列」）。
- 风险（承 t1 §9.1 / t2 §8.2）：**D-06** `NEW_PRODUCTS_READ_DATABASE_URL` 若生产配置独立只读库，`studio_runtime.collect` 用主 session，需另确认 `biz_new_product_*_current` 在主库可读；
  D-01…D-05 的 5 个需决策页本轮未做。

## Context / docs checked

- `docs/delivery/notification-studio-four-groups-coverage-requirements.md`（t1，561 行：§1.2 总览、§3.1-3.5 可接入 4 页字段台账、§4 需决策 5 页、§5 不适用 21 页、§7 R-01…R-18/AC-01…AC-13、§8 白名单）
- `docs/data-sources/decisions/notification-studio-four-groups-decision.md`（t2，521 行：§2.1、§3.1-3.4 候选字段目录、§5 接入规范、§5.7 执行清单）
- `backend/app/modules/notification_rules/studio_sources.py`（原 DATA/QUERIES/SCOPES、`Spec.validate_config`、`evaluate`）、`studio_runtime.py`（`TITLES`、`scoped_source`、`collect`、`render`）
- 模型列：`sem_ads/models.py:78-113`（WalmartSemPerformanceDaily）、`settlement_profit/models.py:310-336`（ReviewAcceleratorSnapshot）、
  `new_products/models.py:146-298`（NewProductRegistry / NewProductPerformanceCurrent / NewProductTrackingCurrent）、`data_pages/models.py:39-71`（LingxingStoreDimension）、`data_pages/store_names.py:1-5`
- `frontend/src/pages/settings/NotificationStudio.tsx:393-398,414`（groups 过滤 / fields）、`frontend/src/config/navigation.ts`（4 个 page_key 现有）
- `docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`
- 未使用外部 Skill / Context7。

## Risk check

- 是否修改 `old-system/`：**否**
- 是否连接数据库：**否**（只跑单元测试；2 个 PG 用例 SKIP）
- 是否修改 `.env` / 密钥：**否**
- 是否调用外部 API：**否**
- 是否影响权限：**否**（未新增权限点；通知编辑复用既有 `write_perm`）
- 是否影响数据库迁移：**否**（无 Alembic 改动、无新表/新列/新索引）
- 是否使用外部 Skill：**否**
- 兼容性：既有 8 个 DATA/QUERIES/SCOPES key 顺序、124 字段 metadata 与顺序不变；`git diff` 仅为追加；`Studio.pages` 返回结构不变。
- 风险点：`store_name` 走既有维表 `dim_lingxing_stores` 的 scalar 子查询（不新增表；`data_pages/store_names.py` 同口径）
  仅用于 `store` scope 的 scope_label；`products_*` 的 `is_currently_tagged` 过滤据 t1 §3.3 的「可带…本轮只作参考」采用当前在册口径；
  `date_range='7DAYS'` 过滤保证「近7天新增评论」标签成立。未验证 PG 实跑（见上）。

## Acceptance checklist

- [x] 按 t1/t2 的可接入清单把未覆盖页加入 `studio_sources.DATA/QUERIES/SCOPES` 与 `studio_runtime.TITLES`（4 页/35 字段；5 需决策 + 21 不适用未写，未编造字段）
- [x] 每个新增页面有真实来源列/同表算式、合法字段（label/unit/枚举/key）、scope 与粒度；条件可 evaluate/render；缺值 None→MISSING_FACTS
- [x] 新增/更新后端与前端测试：pytest `18 passed, 2 skipped`（≥13/2 基线）、vitest 8 passed、npm run build 通过、ruff check/format 通过
- [x] 文档同步 docs/api/notification-studio.md、docs/data-sources/decisions/notification-studio.md、frontend/public/help/notification-studio.html，并新建本报告
- [x] 未改 old-system、未新增迁移/表、未改无关模块

## Next step

1. t4 独立验证：复跑上述 pytest / ruff / vitest / npm run build；有 `APP_ENV=test` + `TEST_DATABASE_URL` 时复跑两个 PG 用例。
2. t5 独立评审：对照 t1 R-13/R-14/R-15 与 t2 §5 的接入规范复核白名单与字段来源；通过后由 captain 集成。
3. D-06 只读库如果生产独立配置，需负责人确认后再当无风险；D-01…D-05 的 5 页另立数据源决策，不在本轮。
