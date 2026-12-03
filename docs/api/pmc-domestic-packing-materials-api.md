# 国内仓 · 耗材清单与打包费 API（D3）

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

## 上线说明

迁移 0107 只建表并写入 15 种纸箱、18 种快递袋的**规格**，不写任何价格（价格不进公开仓库）。上线后由有「维护耗材清单」权限的人在页面录入单价和月打包单价；录入前打包费显示「—」并提示缺价。
