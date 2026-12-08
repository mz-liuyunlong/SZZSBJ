"""订单审核计算实际读的输入列：重算修复 P0 的唯一清单（PRP §3 P0-01 / P0-03 / P0-07）。

`calc.DbLookups` 从各同步表读的列只在这里列一次。同步处理器判「内容真的变了」只比这些列，
输入摘要、批量预载也从这里取；以后计算多读一列，只改这里，比对和摘要自动跟上。
原始记录、row_hash、补拉逻辑不受影响。
"""

from __future__ import annotations

from typing import Final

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
