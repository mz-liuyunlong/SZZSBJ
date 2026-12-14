# 查询平台仓发货单列表 — Redacted Contract Snapshot

| Item | Evidence |
|---|---|
| Interface key | `LX-C99E2D00C76D` |
| Contract status | `READY_FOR_PRP`（原 `DO_NOT_USE`：领星已提供 v2；PMC 按 Rocky 2026-11-27 方案 2 使用 v1，2026-12-14 书面确认见 `PRPs/pmc-wfs-shipment-board.md` §0） |
| Normalized interface source | `docs/integrations/lingxing-walmart-openapi/normalized/interfaces.csv#LX-C99E2D00C76D` |
| Path | `/cepf/warehouse/api/openApi/queryShippingListPage` |
| Method | `POST` |
| Pagination | `offset/length`，每页最多 `200` |
| Rate limit evidence | `10` |
| Scope | 仅 Walmart；全部状态（待配货 / 待发货 / 已发货 / 已作废） |

## Request parameters（文档 8 个；PMC 只用前 4 个）

| Name | Type | PMC 使用 |
|---|---|---|
| `offset` | int | 是 |
| `length` | int | 是（200） |
| `start_time` | string | 是（`YYYY-MM-DD`，按创建时间） |
| `end_time` | string | 是 |
| `store_id` | array | 否 |
| `shipping_list_codes` | array | 否 |
| `shipping_list_status` | int | 否 |
| `cargo_code` | string | 否 |

## Response（只列 PMC 读的字段名）

- `code`、`data.records[]`、`data.total`
- 发货单：`shipping_code`、`shipping_status`、`order_logistics_status`、`logistics_provider_id`、`logistics_channel_id`、`logistics_code`、`warehouse_id`、`head_fee_type`、`creator`、`principal_user_name`、`shipping_remark`、`gmt_create`、`delivery_time`、`actual_delivery_time`、`sail_time`、`expected_arrival_time`、`arrival_time`、`actual_due_time`（文档拼作 `actual_due_ime`）
- `shipping_goods[]`：`cargo_code`、`store_id`、`store_name`、`msku`、`sku`、`gtin`、`product_name`、`shipments_num`、`apply_num`、`box_num`、`quantity_in_case`
- `shipping_logistics[]`：`logistics_number`、`tracking_number`

价格 / 费用相关数组和字段（`shipping_first_lets`、`shipping_accessories`、费用、币种、税）不进 ODS 列，也从 ODS 的 `payload_json` 去掉。

## 使用（PMC WFS 货件看板 PR-1，2026-12-14）

同步 `wfsShippingList`（`lingxing.pmc_wfs.shipping_list.v1`），任务中心默认关闭；写 `ods_lingxing_shipping_lists` / `_items` / `_logistics`（`docs/api/pmc-wfs-lingxing-shipments-tables.md`）。2026-12-14 只读探测：按创建时间过滤生效，近 365 天约 0.8k 张，运单号与众壹单号对得上。与财务 `ods_lingxing_fin_shipping_lists`（v2）互不读写。

只列字段名，不含任何真实单号、店铺、金额或凭证。
