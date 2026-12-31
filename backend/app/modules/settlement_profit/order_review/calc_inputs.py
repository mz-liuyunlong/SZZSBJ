"""订单审核计算实际读的输入列：重算修复 P0 的唯一清单（PRP §3 P0-01 / P0-03 / P0-07）。

`calc.DbLookups` 从各同步表读的列只在这里列一次。同步处理器判「内容真的变了」只比这些列，
输入摘要、批量预载也从这里取；以后计算多读一列，只改这里，比对和摘要自动跟上。
原始记录、row_hash、补拉逻辑不受影响。
"""

from __future__ import annotations

from typing import Final

# 计算代码版本（重算修复 P0-03）：拼进每期的输入摘要。rules / calc 有任何影响结果的改动必须升号，
# 否则输入没变的期会一直跳过、新口径永远算不出来（审核 P0 第一轮二-1）。订单审核 PR-B 上线时升号。
# 2026-12-21.1：WFS 扣费行履约归类、同组 PO 补齐、自发货尾程币种和计费件数修复。
# 2026-12-13.1：成本来源认「发货单:单号」新写法（领星 12-12 改的）；
# 2026-12-12.2：商品无负责人不再待审；.1：退款行按 0、沃尔玛责任退货重新上架费不进订单行
# 2026-12-30.1：自发货采购与头程按海外仓实际出库流水。
# 2026-12-31.1：WFS 拆单销售按各采购单核对出库件数。
CALC_VERSION: Final = "2026-12-31.1"

# 成本计价流水：`DbLookups.flow_segments` 只读出库方向（quantity < 0）、带订单号的现行行，
# 按订单号 + 店铺（或店铺为空）+ GTIN 过滤，读下面这些列。行顺序（source_item_ordinal）、
# serialNumber、dateLocal 等原始字段每次拉取会挪位，不在清单里。
FLOW_CALC_COLUMNS: Final[tuple[str, ...]] = (
    "store_id",
    "order_number",
    "msku",
    "gtin",
    "quantity",
    "cost_source",
    "business_number",
    "business_type",
    "purchase_total_amount",
    "logistics_total_amount",
    "other_total_amount",
    "currency_code",
)

# 沃尔玛账单明细：`calc.load_bill_rows` 按 (店铺, reportKey) 取 delete_flag = 0、没标 missing 的行，
# 按 posted_at、lx_line_id 排序，读下面这些列。row_hash、extra_fields、合计应付等不在清单里。
BILL_CALC_COLUMNS: Final[tuple[str, ...]] = (
    "report_key",
    "report_date",
    "lx_line_id",
    "posted_at",
    "posted_date",
    "delete_flag",
    "transaction_type",
    "transaction_description",
    "amount_type",
    "amount",
    "currency_code",
    "ship_qty",
    "customer_order_no",
    "customer_order_line_no",
    "purchase_order_no",
    "purchase_order_line_no",
    "partner_gtin",
    "partner_item_id",
    "fulfillment_type",
)

# 发货单明细：`DbLookups.shipment_detail` 按 (发货单号, MSKU) 取，读下面这些列。
SHIPPING_DETAIL_CALC_COLUMNS: Final[tuple[str, ...]] = (
    "purchase_price",
    "head_stock_price",
    "per_firstlet_cost",
    "per_tax",
    "wfs_stock_price",
    "currency_code",
    "logistics_way",
)

# 发货单抬头：`DbLookups.shipment_header` 只读物流商（判 WFS 承运），时间、状态等不读。
SHIPPING_LIST_CALC_COLUMNS: Final[tuple[str, ...]] = (
    "logistics_provider_id",
    "logistics_provider_name",
)

# 销售出库单：`DbLookups.outbound_orders` 按 (店铺, 平台订单号) 取、按出库时间排序，读下面这些列；
# items 只读 `calc._outbound_item` 用到的键。
OUTBOUND_CALC_COLUMNS: Final[tuple[str, ...]] = (
    "platform_order_no",
    "order_status",
    "logistics_fee",
    "currency_code",
    "outbound_at",
)
OUTBOUND_ITEM_CALC_KEYS: Final[tuple[str, ...]] = (
    "seller_statement",
    "seller_sku",
    "count",
    "apportion_freight",
    "logistics_freight_currency_code",
)
