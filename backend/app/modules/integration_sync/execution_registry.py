"""Single dispatch contract for executable task-center interfaces.

Catalog-only dependencies and import-only workflows deliberately do not register.
A new handler family must implement a branch in execution.py; new PMC catalog
entries automatically share their family's dispatch, recovery and time budget.
"""

import os

from app.modules.integration_sync.ad_delivery_contract import SPECS as DELIVERY_SPECS
from app.modules.integration_sync.pmc_domestic_catalog import (
    PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY,
)
from app.modules.integration_sync.pmc_purchase_catalog import (
    PMC_PURCHASE_SPECS_BY_INTERFACE_KEY,
)
from app.modules.integration_sync.pmc_wfs_catalog import PMC_WFS_SPECS_BY_INTERFACE_KEY

DATA_PAGES_EXECUTABLE_INTERFACE_KEYS = frozenset(
    {
        "walmartListingList",
        "saleStatPageList",
        "walmartReturnOrderList",
        "walmartAdItemSpList",
        "walmartAdItemSbList",
        "walmartAdItemSvList",
    }
)

# Pair keys prevent a provider with a coincidentally identical interface name
# from acquiring another provider's execution authorization.
EXECUTION_FAMILIES: dict[tuple[str, str], str] = {
    **{("lingxing", key): "data_pages" for key in sorted(DATA_PAGES_EXECUTABLE_INTERFACE_KEYS)},
    **{("lingxing", key): "purchase" for key in PMC_PURCHASE_SPECS_BY_INTERFACE_KEY},
    **{("lingxing", key): "domestic" for key in PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY},
    **{("lingxing", key): "ads_delivery" for key in DELIVERY_SPECS},
    ("lingxing", "walmartCampaignSpList"): "ads_campaign",
    ("lingxing", "productList"): "productlist",
    ("lingxing", "batchGetProductInfo"): "productinfo",
    ("lingxing", "wfsProfitOrder"): "wfs",
    ("lingxing", "lingxingFxRate"): "fx",
    ("lingxing", "walmartBillStatementList"): "walmart_bill",
    ("lingxing", "finShippingList"): "fin",
    ("lingxing", "finShippingDetail"): "fin",
    ("lingxing", "finWmsOutboundOrders"): "fin",
    ("lingxing", "wfsCostValuationFlow"): "wfs_cost_flow",
    # PMC · WFS 货件看板 PR-1：领星货件列表 / 发货单，按创建时间整窗重拉、按键覆盖写
    **{("lingxing", key): "pmc_wfs" for key in PMC_WFS_SPECS_BY_INTERFACE_KEY},
    ("shopify", "shopifyProducts"): "shopify",
    ("shopify", "shopifyAutoPublish"): "shopify",
    ("woocommerce", "woocommerceProducts"): "woo",
    ("woocommerce", "woocommerceAutoPublish"): "woo_publish",
    ("internal", "listingLifecycleGrade"): "listing_lifecycle_grade",
    ("internal", "baseDataOperatingLinkage"): "base_data_linkage",
    ("feishu", "financeApprovalInstances"): "feishu",
    ("walmart", "productSalesSpec"): "sales_spec",
    ("walmart", "walmartAdsBilling"): "ads_billing",
    ("walmart", "walmartSemAds"): "walmart_sem",
    # 财务 · WFS 费用报表自动拉取（WF-1）：每 5 分钟排期 + 投步骤，本身不调沃尔玛
    ("walmart", "walmartWfsFeeReports"): "walmart_wfs_fee",
    # PMC · WFS 待创建货件：确认创建后发 Walmart、每 3 分钟回查（Rocky 2026-11-04 / 12-08）
    ("walmart", "wfsCreationResultPoll"): "wfs_creation",
}
RECOVERABLE_RUNS = tuple(EXECUTION_FAMILIES)
RECOVERABLE_INTERFACE_KEYS = tuple(
    key for provider, key in RECOVERABLE_RUNS if provider == "lingxing"
)

DISPATCH_RESERVATION_SECONDS = 600
DEFAULT_SYNC_HARD_LIMIT = 6 * 60 * 60
SOFT_LIMIT_GRACE_SECONDS = 120


def execution_time_limits(provider: str, interface_key: str) -> tuple[int, int]:
    """Conservative worker-level bounds; backfills retain the longer default."""
    family = EXECUTION_FAMILIES.get((provider, interface_key))
    hard = {
        "ads_campaign": 60 * 60,
        "fx": 60 * 60,
        "wfs": 12 * 60 * 60,
        "walmart_sem": 2 * 60 * 60,
        "walmart_wfs_fee": 10 * 60,
        "wfs_creation": 30 * 60,
    }.get(family or "", DEFAULT_SYNC_HARD_LIMIT)
    return hard - SOFT_LIMIT_GRACE_SECONDS, hard


def sync_dispatch_capacity() -> int:
    """Only dedicated-queue callers use this setting. Fail closed to serial execution."""
    value = os.getenv("INTEGRATION_SYNC_DISPATCH_CAPACITY", "").strip()
    return int(value) if value in {"2", "3"} else 1


def dispatch_group(provider: str, key: str) -> tuple[str, str]:
    """Keep the existing execution locks intact and group dependent publishers."""
    if provider == "lingxing":
        if key in DELIVERY_SPECS:
            return provider, "adsDelivery"
        if key in DATA_PAGES_EXECUTABLE_INTERFACE_KEYS:
            return provider, "dataPages"
        if key in PMC_PURCHASE_SPECS_BY_INTERFACE_KEY:
            return provider, "purchaseBoard"
        if key in {"finShippingList", "finShippingDetail"}:
            return provider, "finShipping"
        if key in {"productList", "batchGetProductInfo"}:
            return provider, "productManagement"
    return provider, key
