# WFS 待创建货件 API（C2a 只读列表，迁移 0114）

2026-12-08。来源：`PRPs/pmc-wfs-creation.md`。复用统一 `SuccessEnvelope`。C2a 不调领星、不调 Walmart，也不写任何表。

## 权限与范围

前缀 `/api/pmc/wfs/pending-packing`。查看需 `page:pmc:wfs-pending-packing:view`。`action:pmc:wfs-pending-packing:create`（高风险，会调 Walmart）本期只登记，C2b 才用。两个权限都不默认授予任何角色。打包单按用户的来源账号范围和店铺数据范围过滤。

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/rows` | 一行 = 一个打包单 × 一个货件。待创建行：惠州仓（16168）已审批、已点打包完成、还有箱子没被货件占用的打包单（被挡住的也列出并写明原因）；货件行：`ops_wfs_creation_tickets` 每票一行，建成后每个货件一行。参数：`store_id`、`keyword`（PK / SKU / ItemID / GTIN / MSKU / 单号 / 货件号；四种状态都按这些字段搜）、`only_test`、`completed_from` / `completed_to`（北京日期）、`statuses`（可重复：`pending` / `submitting` / `failed` / `created`）、`only_overdue`、`page`、`page_size`（≤200）。返回 `items`、`total`、`counts`（四种状态 + `overdue`）。 |
| GET | `/options` | 店铺下拉（`dim_lingxing_stores`）和标红天数 `overdue_days`（固定 3）。 |

## 起算日（Rocky 2026-12-08）

只列打包完成（北京日期）不早于起算日的打包单；更早的历史单不列入、不在系统里补建。起算日由服务器环境变量 `WFS_PENDING_FROM`（YYYY-MM-DD）设置，默认 2026-12-08（国内仓 D1～D4 生产上线当天）。因此生产首日页面只会出现 12-08 及以后在新系统里点了打包完成的单；在那之前仓库还用老办法装箱，生产库里没有这样的历史单。本机预览可把起算日调早以看演示数据。

两个端点的 `meta`：`creation_enabled`（C2a 固定 `false`）、`creation_reason`（按钮置灰原因）、`can_create`、`can_view_store_settings`（决定是否显示「WFS 店铺设置」按钮）、`pending_from`（起算日）。

## 标红

打包完成（北京日期）到今天满 3 天、还有箱子没建货件的待创建行 `pending.overdue = true`（被挡住的单也算，Rocky 2026-12-08），页面标红「打包完成 N 天未建货件」。天数固定，不做设置页（Rocky 2026-12-08）。

打包完成人、确认创建人都显示姓名（`completed_by_name`、`created_by_name`，取 `app_users`）。

## 国内仓联动

一旦打包单有箱子被货件占用（`ops_wfs_box_holds` 有行），国内仓改装箱 / 换箱 / 改报关 / 打包完成 / 未装处置返回 409 `WFS_BOXES_OCCUPIED`；备注、补入库单、同步不受影响。

## 表（迁移 0114，不写数据）

`ops_wfs_creation_operations`（一次确认创建）、`ops_wfs_creation_tickets`（计划货件，`inbound_order_id` 唯一）、`ops_wfs_box_holds`（箱子占用，同一箱只能占一次）、`evt_wfs_creation_events`（只追加记录）。任一表有数据时拒绝回退到 0113。
