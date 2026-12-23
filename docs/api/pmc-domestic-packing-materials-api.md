# 国内仓 · 耗材清单与打包费 API（D3 / D4）

2026-12-03。来源：`PRPs/pmc-domestic-packing-materials-print-fee.md`、`docs/data-sources/decisions/pmc-domestic-packing-fee-decision.md`。复用统一 `SuccessEnvelope`。不调领星、不调沃尔玛。

## 范围和权限

前缀 `/api/pmc/domestic/packing-warehouse`。所有接口需登录并有 `page:pmc:domestic-warehouse-board:view`；写接口另需 `action:pmc:domestic-warehouse-board:packing-materials-manage`（维护耗材清单）。权限只登记，不默认授予任何角色。

所有写接口（新增耗材、追加单价、停用 / 启用、填月打包单价）和装箱写入一样，先过国内仓的数据库写入保护（`require_writable_database`：环境与数据库地址不匹配、或地址带查询参数时返回 403 `LOCAL_DATABASE_ONLY`）。

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /materials | 耗材清单：纸箱 / 快递袋（含当前单价，没录价为 null）、每月打包单价、当前月单价（`labor_current`，没填当月则沿用最近月份并 `estimated=true`）、`can_manage` |
| POST | /materials | 新增纸箱（长宽高）或快递袋（短边 × 长边，自动规范为短边在前），同时填首个单价和生效日；规格重复返回 409 `MATERIAL_SPEC_EXISTS` |
| POST | /materials/{id}/prices | 追加新单价（只追加，不改旧价） |
| POST | /materials/{id}/active | 停用 / 启用；已停用的耗材新装箱时不能选（409 `MATERIAL_DISABLED`），本单已在用的不受影响 |
| POST | /labor-rates | 填某月打包单价（元 / 件，`YYYY-MM`） |

装箱接口 `/orders/{id}/boxes`、`/orders/{id}/rebox` 的箱行改为新格式：`packaging_mode`（`original` 原箱手填尺寸 / `replaced` 换箱选纸箱，尺寸取清单不可改，改了返回 409 `CARTON_DIMENSIONS_CHANGED`）、`carton_material_id`、`bag_material_id`、`bags_per_box`（选了快递袋时必须等于每箱件数）。上线前完成的旧箱行不能再改装箱（409 `LEGACY_BOXES_LOCKED`）。

## 打包费字段（仓库打包列表 / 详情的 `packing_fee`，读时计算，不落表）

| 字段 | 含义 |
|---|---|
| total | 合计（元，按分四舍五入）；算不出时为 null |
| material_fee / labor_fee | 包材费 / 人工费 |
| packed_units | 装箱件数 = Σ 箱数 × 每箱件数 |
| labor_unit_price、labor_month、labor_rate_month、labor_estimated | 用的打包单价、计价月、实际取价的月份、是否沿用（预估） |
| priced_on、final | 计价日（打包完成日，上海时间；未完成按今天）、是否已完成 |
| missing | 算不出的原因：`LEGACY_BOXES`（旧箱行）、`MATERIAL_PRICE_MISSING`（耗材缺当日价格）、`LABOR_RATE_MISSING`（没有可用的打包单价） |
| missing_materials | 缺价格的耗材规格 |

## D4：打印记录、仓库现场新增规格、打包费审核（迁移 0110）

D4 的写接口（记打印、现场新增规格、修改 / 审核打包费）同样先过数据库写入保护（403 `LOCAL_DATABASE_ONLY`）。权限（只登记，不默认授予）：`action:pmc:domestic-warehouse-board:packing-materials-custom-create`（仓库现场新增耗材规格）、`…:packing-fee-view`（查看打包费审核）、`…:packing-fee-edit`（修改打包费）、`…:packing-fee-review`（审核打包费）。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /print-logs | `{order_ids: [...]}`（1–100 张）。打开打印对话框时记一次，只写 `ops_domestic_packing_print_logs`，不改打包单、版本和箱行；返回每张单的 `print_count` / `last_printed_at` / `last_printed_by` |
| POST | /materials/custom | 仓库现场新增规格（`kind`、长宽高或短边长边、`order_id` = 来自哪张打包单）。只建规格不填价，`source=warehouse_custom`；规格已存在时返回已有 id（`created=false`）。需 `packing-materials-custom-create` |
| GET | /materials/unpriced | 「未设单价」提醒：启用中但一条单价都没有的耗材，含来源、谁加的、等了几天、牵涉几张单 |
| GET | /fees | 打包费审核列表：`month`（必填，`YYYY-MM`，按打包完成日）、`store_id`、`state`（pending / approved）、`flag`（unpriced / adjusted / estimated）、`keyword`、分页。返回 `system`（系统算的）/ `reviewed`（审核后）金额、`state`、`frozen`、`stale`（装箱版本变了）、`can_approve` / `approve_blocked`、汇总 `summary`、`can_edit` / `can_review`。需 `packing-fee-view` |
| GET | /fees/{order_id}/events | 修改 / 审核流水（append-only） |
| POST | /fees/{order_id}/edit | `{box_set_version, adjusted_material_fee?, adjusted_labor_fee?, note?, reason}`：改审核后金额，原因必填；系统金额不变。版本不符 409 `BOX_SET_VERSION_CHANGED`，没改任何值 409 `NO_CHANGE`，已审核 409 `FEE_ALREADY_APPROVED`。需 `packing-fee-edit` |
| POST | /fees/approve | `{items: [{order_id, box_set_version}]}`（1–200 张）：审核通过并冻结当时金额；打包单价是「预估」的单不能通过（`skipped` 里 `LABOR_RATE_ESTIMATED`，先用 edit 填人工费）。需 `packing-fee-review` |

仓库打包列表 / 详情新增字段：`print_count`、`last_printed_at`、`last_printed_by`、`product_image_url`；`packing_fee` 新增 `review_state`（审核通过后显示冻结金额）。耗材清单每条新增 `source`、`created_by_name`、`created_from_order_pk`、`price_missing`。「退回」动作已取消：0110 之前（5173 本地版本）留下的 `returned` 记录按待审核显示。

## D5：产品标签（迁移 0132）

PRP：`PRPs/pmc-domestic-packing-product-label.md`。仓库打包每行加「产品标签」：一张打包单出 1 张 50×30mm 标签（Code128 编 14 位 GTIN，条码下 GTIN 号，英文品名超长时中间省略并保留末两字符，底行左 SKU、右 CN），份数仓库在打印机上设。GTIN、SKU、MSKU 来自审批快照。仅取同来源账号、同店铺、同 ItemID 且 SKU、MSKU、补零 GTIN 均相符的当前 Listing 英文标题，重印时标题可能变化。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /orders/{id}/product-label.pdf | 权限同查看（`page:pmc:domestic-warehouse-board:view`）+ 来源账号范围；只认已审批的单，否则 404。成功 `200 application/pdf`，`Content-Disposition: inline; filename="<MSKU>_<GTIN14>.pdf"`（MSKU 里字母数字 `-_` 以外换 `_`），`Cache-Control: no-store`，`X-Content-Type-Options: nosniff`。出不了 → 422，`code` = `PACKING_LABEL_GTIN_MISSING`（快照无 GTIN）/ `PACKING_LABEL_GTIN_INVALID`（不是 12～14 位数字或校验位不对；GTIN-8 不收）/ `PACKING_LABEL_MSKU_MISSING` / `PACKING_LABEL_MSKU_INVALID`（含可打印 ASCII 以外的字符）/ `PACKING_LABEL_LISTING_MISMATCH`（无匹配商品）/ `PACKING_LABEL_TEXT_INVALID`（英文标题或 SKU 无法排印）。本接口不写库 |
| POST | /print-logs | 请求体加可选 `kind`：`packing_slip`（默认，打印打包单，原口径不变）/ `product_label`（打开产品标签计一次：只许 1 张单、且该单能出标签，否则 422 同上码）。返回带 `kind` |

列表 / 详情新增：`label_ready`、`label_block_reason`（与接口同一个校验函数，`label_ready=true` 的单接口必 200）、`label_open_count`、`label_last_opened_at`、`label_last_opened_by`；`print_count` 等只算 `packing_slip`。后端只认 `Authorization: Bearer`，前端用 `backendFile` 带头取 PDF 再在新窗口打开，成功后调 `/print-logs kind=product_label`。

迁移 0132 给 `ops_domestic_packing_print_logs` 加 `kind`（`String(16)`，非空，默认 `packing_slip`，已有行即为 `packing_slip`）和 CHECK `packing_print_kind`；有 `product_label` 行时拒绝回滚，不删数据。

## 上线说明

迁移 0108 只建表并写入 15 种纸箱、18 种快递袋的**规格**，不写任何价格（价格不进公开仓库）。上线后由有「维护耗材清单」权限的人在页面录入单价和月打包单价；录入前打包费显示「—」并提示缺价。

迁移 0110 只建 `ops_domestic_packing_print_logs`、`ops_domestic_packing_fee_reviews`、`ops_domestic_packing_fee_review_events` 三张表，给 `ops_domestic_packing_materials` 加 `source` / `created_from_order_id`（旧行一律 `catalog`），并登记 4 个权限；不动任何角色、用户授权。有打印记录、审核记录或仓库现场新增的规格时 0110 拒绝回滚。
