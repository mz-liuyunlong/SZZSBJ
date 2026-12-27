"""REPORT-03/04/05. Read one explicit LA date window without scheduling or delivery."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.core.permission_policy_v2 import permission_for_request
from app.core.permissions import has_permission, require_permission
from app.modules.data_pages import order_profit_range_aggregation as profit
from app.modules.data_pages.field_access import (
    ORDER_PROFIT_GROSS_PROFIT_PERMISSION,
    ORDER_PROFIT_MARGIN_PERMISSION,
    filter_order_profit_list_data,
)
from app.modules.data_pages.models import DailySalesItemDayMart as Mart
from app.modules.data_pages.registry import DATA_PAGE_API_REGISTRY
from app.modules.data_pages.schemas import OrderProfitListData, OrderProfitQuery
from app.modules.data_pages.service import OrderProfitService
from app.modules.integration_sync.dependencies import require_source_account_scope

type ReportCode = Literal["REPORT-03", "REPORT-04", "REPORT-05"]
type Groups = dict[str | None, Totals]


@dataclass(frozen=True)
class Totals:
    rows: int
    sales: Decimal | None
    order_profit: Decimal | None
    margin_pct: Decimal | None
    ads: Decimal | None
    sem: Decimal | None
    ads_including_sem: Decimal | None
    missing: dict[str, int]

    @property
    def profit_warning(self) -> str | None:
        count = self.missing.get("gross_profit_amount", 0)
        return f"本币种有 {count} 行缺少订单利润，汇总仅计入已知金额。" if count else None


@dataclass(frozen=True)
class CurrencyReport:
    currency_code: str | None
    overall: Totals
    stores: Groups
    owners: Groups
    differences: dict[str, dict[str, Decimal]]


@dataclass(frozen=True)
class PerformanceReport:
    code: ReportCode
    start_date_la: date
    end_date_la: date
    source_rows: int
    currencies: tuple[CurrencyReport, ...]


def _key(value: str | None) -> str | None:
    return (value or "").strip() or None


def _split(row: Mart, show_profit: bool):
    # The page uses the first currency label. Partition before calling its summary
    # so even a single row with different sales and expense currencies stays safe.
    sales = _key(row.sales_currency_code)
    if not show_profit:
        yield sales, row
        return
    gross = _key(row.gross_profit_currency_code)
    ads = _key(row.ad_spend_currency_code)
    if sales == gross == ads:
        yield sales, row
        return
    # A null amount without a unit is a gap in the sales row, not a new bucket.
    if gross is None and row.gross_profit_amount is None:
        gross = sales
    for code in dict.fromkeys((sales, gross, ads)):
        yield (
            code,
            Mart(
                store_id=row.store_id,
                owner_ref=row.owner_ref,
                sales_amount=row.sales_amount if code == sales else None,
                gross_profit_amount=row.gross_profit_amount if code == gross else None,
                ad_spend_amount=row.ad_spend_amount if code == ads else None,
                sem_ad_spend_amount=row.sem_ad_spend_amount if code == ads else None,
                cost_status=row.cost_status,
                sales_currency_code=sales,
                gross_profit_currency_code=gross,
                ad_spend_currency_code=ads,
            ),
        )


def _totals(rows: list[Mart], code: str | None, show_profit: bool, show_margin: bool) -> Totals:
    # _split preserves the original units. Only nulls belonging to this bucket
    # represent missing data; the other nulls are placeholders for foreign amounts.
    fields = {"sales_amount": "sales_currency_code"}
    if show_profit:
        fields.update(
            gross_profit_amount="gross_profit_currency_code",
            ad_spend_amount="ad_spend_currency_code",
            sem_ad_spend_amount="ad_spend_currency_code",
        )
    applicable = dict.fromkeys(fields, 0)
    missing = dict.fromkeys(fields, 0)
    for row in rows:
        for field, unit in fields.items():
            if _key(getattr(row, unit)) == code:
                applicable[field] += 1
                if getattr(row, field) is None:
                    missing[field] += 1
    if show_profit:
        missing["incomplete_cost"] = sum(row.cost_status != "complete" for row in rows)
        missing["currency_mismatch"] = sum(
            len(
                {
                    _key(r.sales_currency_code),
                    _key(r.gross_profit_currency_code),
                    _key(r.ad_spend_currency_code),
                }
            )
            > 1
            for r in rows
        )
    if code is None:
        # Never apply the page's USD fallback to amounts without a unit.
        missing["currency"] = len(rows)
        return Totals(len(rows), None, None, None, None, None, None, missing)

    summary = filter_order_profit_list_data(
        OrderProfitListData(items=[], summary=profit._summary_from_daily_rows(rows)),
        can_view_gross_profit=show_profit,
        can_view_profit_margin=show_margin,
    ).summary
    # Missing profit contributes zero to the page summary. A different currency
    # is not a zero profit, so keep split sales/profit amounts out of ratios.
    margin = (
        summary.table_totals.usd.get("gross_margin")
        if summary.table_totals
        and show_profit
        and show_margin
        and not missing["sales_amount"]
        and applicable["sales_amount"] == applicable["gross_profit_amount"] == len(rows)
        else None
    )
    return Totals(
        len(rows),
        summary.sales_amount if applicable["sales_amount"] else None,
        summary.order_profit_amount if applicable.get("gross_profit_amount") else None,
        margin,
        summary.ad_spend_amount if applicable.get("ad_spend_amount") else None,
        summary.sem_ad_spend_amount if applicable.get("sem_ad_spend_amount") else None,
        summary.total_ad_spend_amount if applicable.get("ad_spend_amount") else None,
        missing,
    )


def _differences(total: Totals, groups: Groups) -> dict[str, Decimal]:
    # Percentages are recomputed per group and are never additive.
    result = {}
    for field in ("rows", "sales", "order_profit", "ads", "sem", "ads_including_sem"):
        expected = getattr(total, field)
        if expected is not None:
            values = (getattr(group, field) for group in groups.values())
            delta = sum(value for value in values if value is not None) - expected
            if delta:
                result[field] = Decimal(delta)
    return result


def _currency_report(
    code: str | None, rows: list[Mart], show_profit: bool, show_margin: bool
) -> CurrencyReport:
    def group_by(field: str) -> Groups:
        groups = defaultdict(list)
        for row in rows:
            groups[_key(getattr(row, field))].append(row)
        return {
            key: _totals(items, code, show_profit, show_margin) for key, items in groups.items()
        }

    overall = _totals(rows, code, show_profit, show_margin)
    stores = group_by("store_id")
    owners = group_by("owner_ref")
    return CurrencyReport(
        code,
        overall,
        stores,
        owners,
        {"stores": _differences(overall, stores), "owners": _differences(overall, owners)},
    )


def performance_report(
    session: Session,
    *,
    principal: Principal,
    code: ReportCode,
    start_date_la: date,
    end_date_la: date,
) -> PerformanceReport:
    """Use a trusted authenticated principal and the same scope as GET order-profit."""
    page = DATA_PAGE_API_REGISTRY["order_profit"]
    require_permission(permission_for_request("GET", page.route_path, page.permission))(principal)
    if code not in ("REPORT-03", "REPORT-04", "REPORT-05"):
        raise ValueError("Unsupported performance report")
    if type(start_date_la) is not date or type(end_date_la) is not date:
        raise ValueError("Explicit LA business dates required")
    if start_date_la > end_date_la or (code == "REPORT-03" and start_date_la != end_date_la):
        raise ValueError("Invalid LA business date window")

    refs = require_source_account_scope(principal, None, session)
    show_profit = has_permission(principal, ORDER_PROFIT_GROSS_PROFIT_PERMISSION)
    show_margin = has_permission(principal, ORDER_PROFIT_MARGIN_PERMISSION)
    rows = profit._filtered_daily_sales_rows(
        OrderProfitService(session),
        query=OrderProfitQuery(start_date=start_date_la, end_date=end_date_la),
        account_refs=refs,
    )
    buckets: dict[str | None, list[Mart]] = defaultdict(list)
    source_rows = 0
    for row in rows:
        if row.source_account_ref in refs and start_date_la <= row.business_date_la <= end_date_la:
            source_rows += 1
            for currency, part in _split(row, show_profit):
                buckets[currency].append(part)
    return PerformanceReport(
        code,
        start_date_la,
        end_date_la,
        source_rows,
        tuple(
            _currency_report(currency, items, show_profit, show_margin)
            for currency, items in buckets.items()
        ),
    )
