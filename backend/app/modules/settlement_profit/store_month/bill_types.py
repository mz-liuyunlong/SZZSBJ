"""店铺级账单行 → 去向（结算利润方案 v0.8 §2 对照表、主方案 §8.10）。

店铺级账单行 = 订单审核 ``group_order_rows`` 丢掉的行：``categorize`` 判为 store / excluded 的行
（不论有没有订单号），加上没有订单号的行。这里按 transactionDescription 定去向；
没见过的描述 → 待指定（来自结算单，参与对平）并告警，不猜。

每一行落在对平公式里有且只有一项（主方案 §8.10）。
"""

from __future__ import annotations

from typing import Final, Literal

# 去向
Destination = Literal[
    "storage_fee",  # 按 ItemID 分摊的店铺级费用（仓储费报表占比）
    "transfer_fee",  # 按 ItemID 分摊（件数），店铺级审核项目
    "review_accelerator",  # 按 ItemID 分摊（评价加速器权重），店铺级审核项目
    "discount_back",  # 店铺合计单列「WFS 费用返还」，不分摊
    "wfs_service_bill",  # 店铺合计单列「WFS 服务费（结算单口径）」，只为对平
    # 没有订单号的多渠道配送费：店铺合计单列、待审（导师回复 44；带订单号的跟订单审核走）
    "mcf_store",
    "ad_diff",  # 广告扣款：只列差异，不计入总额
    "inbound_diff",  # 入库运输费：只列差异，不计入总额
    "company_income",  # 公司收入：不计入总额，另列
    "unassigned",  # 待指定（来自结算单，参与对平）
]

DESTINATIONS: Final[dict[str, Destination]] = {
    "WFS StorageFee": "storage_fee",
    "WFS InventoryTransferFee": "transfer_fee",
    "Review Accelerator": "review_accelerator",
    "WFS DiscountAdjustment": "discount_back",
    "SEM Marketing": "ad_diff",
    "Walmart Product Advertising": "ad_diff",
    "WFS InboundTransportationFee": "inbound_diff",
    "Misc Invoices": "company_income",
    "Walmart Product Advertising Credits": "company_income",
    # 以 WFS 开头的其他服务费：只为对平按原金额计入（利润只用 WFS 费用明细，不算两次）
    "WFS LostInventory": "wfs_service_bill",
    "WFS FoundInventory": "wfs_service_bill",
    "WFS Refund": "wfs_service_bill",
    "WFS DamageInWarehouse": "wfs_service_bill",
    "WFS InventoryDisposalOrder": "wfs_service_bill",
    "WFS Charge": "wfs_service_bill",
    "WFS InventoryRemovalOrder": "wfs_service_bill",
    "WFS PrepServiceFee": "wfs_service_bill",
    "WFS RC_InventoryDisposalFee": "wfs_service_bill",
    "WFS Return Processing Fee": "wfs_service_bill",
    "WFS Returned Item Disposal Fee": "wfs_service_bill",
    # 带订单号、订单行不收：照 WFS 退货处理费（导师回复 9）
    "Walmart Fault Return Restocked": "wfs_service_bill",
    # 多渠道配送费本来进订单行（MCF 记发货店，跟订单审核走）；没有订单号时才会落到这里 →
    # 店铺合计单列一项「多渠道配送费（无订单号）」，在结算利润审核（导师回复 44）
    "WFS MultiChannelFulfillmentFee": "mcf_store",
}

# 按 ItemID 分摊的三类（分不出的部分 → 待指定）
ALLOCATED: Final[frozenset[Destination]] = frozenset(
    {"storage_fee", "transfer_fee", "review_accelerator"}
)
# 不计入对平总额（只列差异 / 另列）
OUTSIDE_TOTAL: Final[frozenset[Destination]] = frozenset(
    {"ad_diff", "inbound_diff", "company_income"}
)


def destination(description: str | None) -> Destination:
    """没见过的描述 → unassigned（调用方告警）。

    以 WFS 开头但不在表里的也走 unassigned：先补表再上线。"""
    return DESTINATIONS.get((description or "").strip(), "unassigned")


def known(description: str | None) -> bool:
    return (description or "").strip() in DESTINATIONS
