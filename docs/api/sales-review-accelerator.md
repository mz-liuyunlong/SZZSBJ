# 销售 → 评价加速器接口

沃尔玛评价加速器（Review Accelerator）的报名快照、每周新增评论和每月扣费，给「销售 → 评价加速器」页面用。全部只读。
口径：`features/finance/context/decisions.md` 2026-12-14 第 10～13 条（Rocky）。

## 权限

| 接口 | 权限 |
|---|---|
| `GET /items`、`/summary`、`/options` | `page:sales:review-accelerator:view` |
| `GET /items/export` | 上面的查看权限 + `action:sales:review-accelerator:export` |

两个键暂时没登记进权限表，只有超管（`*`）有；以后和财务各页导出键一起登记，默认只给管理员。

## 公共参数（items、summary、items/export）

| 参数 | 说明 |
|---|---|
| `start`、`end` | 快照日区间（含两端），不超过 3 年；页面默认最近 8 周 |
| `store_id` | 可重复，领星店铺 ID（纯数字）；不传 = 全部 |
| `owner` | 负责人（包含）：产品管理负责人或 Listing 负责人，同 Listing 管理 |
| `status` | 报名状态（沃尔玛原样，如 `ENROLLED`） |
| `sku_or_item` | 商品 ID（精确）、快照 SKU、Listing 的 MSKU 或本地 SKU（不分大小写） |

## GET /api/sales/review-accelerator/items

一行 = 快照日 × 店铺 × 商品（`ods_walmart_review_accelerator_snapshots`，每店每周一份），按快照日倒序 → 店铺 → 新增评论多到少 → 商品排序；
`page`、`page_size`（最大 200，默认 50）。

每行：`snapshot_date`、`store_id`、`store_name`（只从店铺维表取）、`item_id`、`matched`、`msku`、`local_sku`、`product_name`、`owner`、
`status`、`enrolled_at`、`reviews_collected`（快照日前 7 天新增评论）、`price_usd`。

- 商品信息按「店铺 + 商品 ID」取 Listing 管理当前数据（同 SEM 广告活动）；对不上 `matched = false`，`msku` 用快照 SKU，页面写「未匹配」。
- `price_usd`：快照日当天（UTC）结束前最近一次监控记录的售价，空则划线价（同结算利润分摊评价加速器用的价）；没有监控记录为空。

## GET /api/sales/review-accelerator/summary

| 字段 | 口径 |
|---|---|
| `latest_snapshot_date` | 筛选区间里最近一个快照日 |
| `enrolled_items` | 那一天状态为 `ENROLLED` 的商品数 |
| `week_new_reviews` | 那一天的新增评论合计 |
| `month`、`month_new_reviews` | `end` 所在自然月的快照，同店同 ISO 周只认最新一份（同结算利润口径），新增评论相加 |
| `month_fee_usd` | `end` 所在自然月沃尔玛账单里 `Review Accelerator` 行合计取负（扣费显示为正数，返还冲减），只按店铺筛选 |

## GET /api/sales/review-accelerator/options

`stores`（有快照的店铺，名称只从店铺维表取）、`statuses`（出现过的报名状态）。

## GET /api/sales/review-accelerator/items/export

参数同 items（不带分页），导出全部行，最多 5 万行，超过 422 `EXPORT_TOO_LARGE`。列同页面，两行格拆成单独列；商品 ID、MSKU 写文字，售价写数字，
报名时间按北京时间。每次导出写审计事件（`event_type = finance_export`，`target_key = sales_review_accelerator`）。

## 错误码

| 码 | HTTP | 说明 |
|---|---|---|
| `REVIEW_ACC_RANGE_INVALID` | 422 | 日期区间不合格 |
| `REVIEW_ACC_PAGE_INVALID` | 422 | 分页参数不合格 |
| `REVIEW_ACC_STORE_INVALID` | 422 | 店铺参数不是纯数字 |
| `EXPORT_TOO_LARGE` | 422 | 导出超过 5 万行 |
