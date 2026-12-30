"""Workbook columns are allowlisted. Text stays inline, including IDs and formula-like SKU names."""

from operator import attrgetter

from app.core.api import ApiError
from app.modules.settlement_profit.order_review.export import MONEY_STYLE, Column, write_xlsx

from .schemas import OperationPlanProductListData

OPERATIONS = {"normal": "正常运营", "new_product": "新品培育", "clearance": "清货中"}
PLANS = {
    "normal": "正常",
    "lagging": "落后",
    "severe_lagging": "严重落后",
    "unplanned": "未制定",
    "clearance": "清货",
}


def numeric(title: str, field: str) -> Column:
    return Column(title, 21, attrgetter(field), MONEY_STYLE)


def completion(title: str, prefix: str) -> Column:
    # Match the product cell, including negative targets. Summary rates use
    # a separate one-decimal representation and clamp negative targets.
    def value(row):
        actual = getattr(row, prefix + "_actual_amount")
        target = getattr(row, prefix + "_target_amount")
        return actual * 100 / target if target else 0

    return Column(title, 21, value, MONEY_STYLE)


def workbook(
    data: OperationPlanProductListData, period: str, *, profit: bool, margin: bool
) -> bytes:
    if len(data.items) != data.total:
        raise ApiError(
            code="PLAN_EXPORT_STALE", status_code=409, message="数据有变化，请刷新后重试"
        )
    if not data.items or data.total >= 1048576:
        raise ApiError(
            code="PLAN_EXPORT_SIZE",
            status_code=422,
            message="无可导出数据或超出 Excel 行数限制，请调整筛选",
        )
    columns = [
        Column("周期", 14, lambda _: period),
        Column("商品ID", 22, attrgetter("item_id")),
        Column("品名", 38, attrgetter("product_name")),
        Column("SKU", 20, attrgetter("sku")),
        Column("店铺", 34, lambda r: " / ".join(r.store_names) or r.store_name),
        Column("负责人", 18, lambda r: r.owner_name or r.owner_ref or "未分配"),
        numeric("上期销售额（USD）", "last_sales_amount"),
    ]
    if profit:
        columns.append(numeric("上期毛利润（USD）", "last_gross_profit_amount"))
        if margin:
            columns.append(numeric("上期毛利率（%）", "last_gross_profit_rate"))
    columns.extend(
        [
            Column("本期销量（件）", 16, attrgetter("sales_actual_qty")),
            numeric("销售目标（USD）", "sales_target_amount"),
            numeric("实际销售额（USD）", "sales_actual_amount"),
            completion("销售完成率（%）", "sales"),
            numeric("预计销售额（USD）", "sales_forecast_amount"),
        ]
    )
    if profit:
        columns.extend(
            [
                numeric("毛利目标（USD）", "gross_profit_target_amount"),
                numeric("实际毛利（USD）", "gross_profit_actual_amount"),
                completion("毛利完成率（%）", "gross_profit"),
                numeric("预计毛利（USD）", "gross_profit_forecast_amount"),
            ]
        )
    columns.extend(
        [
            Column("WFS库存", 14, attrgetter("wfs_available_qty")),
            Column("在途", 14, attrgetter("inbound_qty")),
            Column("本期到仓", 14, attrgetter("arriving_qty")),
            numeric("目标支撑（%）", "inventory_support_rate"),
            Column("运营状态", 16, lambda r: OPERATIONS[r.operation_status]),
            Column("计划状态", 16, lambda r: PLANS[r.plan_status]),
            Column("库存状态", 16, lambda r: "库存风险" if r.stock_status == "risk" else "正常"),
        ]
    )
    return write_xlsx("商品计划", columns, data.items)
