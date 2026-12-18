"""Pure normalization of a complete Lingxing V2 Walmart settlement collection.

Sales and delivery charges are separate transactions. Never infer quantity
from a charge row, and never turn a credit into a charge with abs().
This module has no network, database or automatic-case side effects.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any


class WfsV2CollectionError(ValueError):
    """A malformed or incomplete provider collection cannot be evidence."""


@dataclass(frozen=True)
class WfsV2Order:
    store_id: str
    msku: str
    platform_order_no: str
    currency: str
    sales_units: Decimal
    actual_fee: Decimal
    sale_source_id: str
    fee_source_ids: tuple[str, ...]
    settlement_date: date


@dataclass(frozen=True)
class WfsV2OrderReview:
    store_id: str
    platform_order_no: str
    msku: str
    reason: str
    fee_source_ids: tuple[str, ...]
    settlement_date: date


@dataclass(frozen=True)
class WfsV2Result:
    orders: tuple[WfsV2Order, ...]
    captured_count: int
    fee_order_count: int
    missing_sales_count: int
    multiple_sales_count: int
    credit_review_count: int
    sale_without_fee_count: int
    missing_sales_keys: tuple[tuple[str, str, str], ...] = ()
    boundary_review_count: int = 0
    order_reviews: tuple[WfsV2OrderReview, ...] = ()

    @property
    def eligible_for_detection(self) -> bool:
        return bool(self.orders) and not (
            self.missing_sales_count
            or self.multiple_sales_count
            or self.credit_review_count
            or self.boundary_review_count
            or self.order_reviews
        )


def _identity(value: object) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    return str(value).strip()


def _number(value: object) -> Decimal:
    if value is None or value == "" or isinstance(value, bool):
        raise WfsV2CollectionError("WFS_V2_NUMERIC_FIELD_MISSING")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise WfsV2CollectionError("WFS_V2_INVALID_NUMBER") from exc
    if not result.is_finite():
        raise WfsV2CollectionError("WFS_V2_INVALID_NUMBER")
    return result


def _date(value: object) -> date:
    try:
        return date.fromisoformat(_identity(value)[:10])
    except ValueError as exc:
        raise WfsV2CollectionError("WFS_V2_INVALID_DATE") from exc


def normalize_v2_collection(
    rows: list[dict[str, Any]],
    *,
    expected_total: int,
    expected_store_id: str,
    window_start: date,
    window_end: date,
    prior_rows: list[dict[str, Any]] | None = None,
    prior_window_start: date | None = None,
) -> WfsV2Result:
    """Pair complete API rows in one account/store/window, not one page.

    The caller must independently prove pagination completeness and account
    scope. Missing or ambiguous sales and credit-bearing orders are withheld
    from detection. Cross-window sales require a separately verified lookup.
    """
    if (
        type(expected_total) is not int
        or expected_total < 0
        or len(rows) != expected_total
        or not expected_store_id
        or window_start > window_end
    ):
        raise WfsV2CollectionError("WFS_V2_COLLECTION_INCOMPLETE")

    sales: dict[tuple[str, str, str], list[tuple[str, Decimal]]] = defaultdict(list)
    fees: dict[tuple[str, str, str], list[tuple[str, Decimal, date]]] = defaultdict(list)
    seen: set[str] = set()

    boundary_fee_keys: set[tuple[str, str, str]] = set()
    fulfilment_review_keys: set[tuple[str, str, str]] = set()
    if prior_rows and (prior_window_start is None or prior_window_start >= window_start):
        raise WfsV2CollectionError("WFS_V2_PRIOR_SCOPE_INVALID")
    for row, is_prior in [(r, False) for r in rows] + [(r, True) for r in prior_rows or []]:
        if not isinstance(row, dict):
            raise WfsV2CollectionError("WFS_V2_INVALID_ROW")
        if _identity(row.get("storeId")) != expected_store_id:
            raise WfsV2CollectionError("WFS_V2_STORE_MISMATCH")
        if _identity(row.get("platformCode")) != "10008":
            raise WfsV2CollectionError("WFS_V2_PLATFORM_MISMATCH")
        if _identity(row.get("currency")) != "USD":
            raise WfsV2CollectionError("WFS_V2_CURRENCY_MISMATCH")
        uid = _identity(row.get("uniqueId"))
        if not uid or uid in seen:
            raise WfsV2CollectionError("WFS_V2_MISSING_OR_DUPLICATE_ID")
        seen.add(uid)
        settled = _date(row.get("settlementTime"))
        if is_prior:
            if prior_window_start is None or not prior_window_start <= settled < window_start:
                raise WfsV2CollectionError("WFS_V2_PRIOR_DATE_OUT_OF_SCOPE")
        elif not window_start <= settled <= window_end:
            raise WfsV2CollectionError("WFS_V2_DATE_OUT_OF_SCOPE")

        items = row.get("profitItems")
        if not isinstance(items, dict):
            raise WfsV2CollectionError("WFS_V2_DETAIL_REQUIRED")
        fee = _number(items.get("walmartWfsDeliveryFee"))
        txn = _identity(row.get("transactionType"))
        if txn not in {"销售", "其他", "退货", "退款"}:
            raise WfsV2CollectionError("WFS_V2_UNKNOWN_TRANSACTION")
        fulfilment = _identity(row.get("fulfilmentType"))
        if fee != 0 and fulfilment != "平台发货":
            sku = _identity(row.get("msku"))
            order = _identity(row.get("platformOrderNo"))
            if not sku or not order:
                raise WfsV2CollectionError("WFS_V2_ORDER_IDENTITY_REQUIRED")
            if txn != "其他":
                raise WfsV2CollectionError("WFS_V2_UNEXPECTED_FEE_TRANSACTION")

            key = (expected_store_id, order, sku)
            fulfilment_review_keys.add(key)
            if is_prior:
                boundary_fee_keys.add(key)
            else:
                fees[key].append((uid, fee, settled))
            continue
        if fulfilment != "平台发货" or (txn != "销售" and fee == 0):
            continue

        sku = _identity(row.get("msku"))
        if sku.upper().startswith("CS"):
            continue
        order = _identity(row.get("platformOrderNo"))
        if not sku or not order:
            raise WfsV2CollectionError("WFS_V2_ORDER_IDENTITY_REQUIRED")
        key = (expected_store_id, order, sku)

        if txn == "销售":
            qty = _number(items.get("commonSalesVolume"))
            if qty <= 0 or qty != qty.to_integral_value():
                raise WfsV2CollectionError("WFS_V2_INVALID_SALES_QUANTITY")
            sales[key].append((uid, qty))
        if fee != 0:
            # The observed charge contract is an Other transaction; unexpected
            # nonzero fee types must not silently enter verified evidence.
            if txn != "其他":
                raise WfsV2CollectionError("WFS_V2_UNEXPECTED_FEE_TRANSACTION")
            if is_prior:
                boundary_fee_keys.add(key)
            else:
                fees[key].append((uid, fee, settled))

    orders = []
    missing_sales = multiple_sales = credit_review = boundary_review = 0
    missing_keys: list[tuple[str, str, str]] = []
    reviews: list[WfsV2OrderReview] = []
    for key, fee_rows in sorted(fees.items()):
        sale_rows = sales.get(key, [])
        reason = None
        if key in fulfilment_review_keys:
            reason = "fulfilment_unverified"
        elif key in boundary_fee_keys:
            boundary_review += 1
            reason = "boundary_fee"
        elif any(amount > 0 for _, amount, _ in fee_rows):
            credit_review += 1
            reason = "fee_credit"
        elif not sale_rows:
            missing_sales += 1
            missing_keys.append(key)
            reason = "missing_sales"
        elif len(sale_rows) != 1:
            multiple_sales += 1
            reason = "multiple_sales"
        if reason is not None:
            reviews.append(
                WfsV2OrderReview(
                    store_id=key[0],
                    platform_order_no=key[1],
                    msku=key[2],
                    reason=reason,
                    fee_source_ids=tuple(sorted(uid for uid, _, _ in fee_rows)),
                    settlement_date=max(day for _, _, day in fee_rows),
                )
            )
            continue
        sale_id, qty = sale_rows[0]
        orders.append(
            WfsV2Order(
                store_id=key[0],
                msku=key[2],
                platform_order_no=key[1],
                currency="USD",
                sales_units=qty,
                actual_fee=-sum((amount for _, amount, _ in fee_rows), Decimal("0")),
                sale_source_id=sale_id,
                fee_source_ids=tuple(sorted(uid for uid, _, _ in fee_rows)),
                settlement_date=max(day for _, _, day in fee_rows),
            )
        )
    return WfsV2Result(
        orders=tuple(orders),
        captured_count=len(rows),
        fee_order_count=len(fees),
        missing_sales_count=missing_sales,
        multiple_sales_count=multiple_sales,
        credit_review_count=credit_review,
        sale_without_fee_count=len(sales.keys() - fees.keys()),
        missing_sales_keys=tuple(missing_keys),
        boundary_review_count=boundary_review,
        order_reviews=tuple(reviews),
    )
