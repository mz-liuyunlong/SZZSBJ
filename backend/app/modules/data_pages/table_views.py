"""Server-owned column policy for Daily Sales."""

from app.modules.table_views import TableViewPolicy, table_view_router

DAILY_SALES = TableViewPolicy(
    page="sales_daily_sales",
    path="/api/sales/daily-sales/table-views",
    permission="page:sales:daily-sales:view",
    fixed=("image", "mskuProductId", "skuProductName"),
    allowed=frozenset(
        {
            "image",
            "date",
            "store",
            "owner",
            "sevenDaySales",
            "mskuProductId",
            "skuProductName",
            "platform",
            "salesVolume",
            "orderCount",
            "salesAmount",
            "averagePrice",
            "sampleQuantity",
            "sampleExcludedAmount",
            "returnCount",
            "refundLossAmount",
            "returnRate30Days",
            "adSpend",
            "semAdSpend",
            "totalAdSpend",
            "adRatio",
            "wfsDeliveryFee",
            "wfsLowPriceSurcharge",
            "wfsDeliveryUnitPrice",
            "commission",
            "purchaseCost",
            "purchaseUnitPriceCny",
            "firstLegCost",
            "firstLegUnitPriceCny",
            "storageFee",
            "storageUnitPrice",
            "wfsAvailableInventory",
            "orderProfit",
            "profitMargin",
            "roi",
            "costStatus",
            "systemOperationLog",
            "operationLog",
            "actions",
        }
    ),
)

router = table_view_router(DAILY_SALES)
