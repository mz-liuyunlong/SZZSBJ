"""Pure decision rules for the scheduled alert scripts.

Kept free of I/O so the business thresholds can be reviewed and tested alone.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

VARIANT_PRODUCT_TAG = "变体产品"
LISTING_ABNORMAL_STATUS = "SYSTEM PROBLEM"


def classify_no_order(orders7: int, orders5: int, orders3: int) -> int | None:
    """Return the exclusive 7/5/3-day no-order bucket (priority 7 > 5 > 3)."""
    if orders7 == 0:
        return 7
    if orders5 == 0:
        return 5
    if orders3 == 0:
        return 3
    return None


def weighted_margin_pct(
    sales_amount: Decimal | None, gross_profit_amount: Decimal | None
) -> Decimal | None:
    """7-day composite margin = total gross profit / total sales amount * 100."""
    if sales_amount is None or gross_profit_amount is None or sales_amount <= 0:
        return None
    return gross_profit_amount / sales_amount * 100


def is_low_margin(
    sales_amount: Decimal | None,
    gross_profit_amount: Decimal | None,
    threshold_pct: Decimal = Decimal("8"),
) -> bool:
    margin = weighted_margin_pct(sales_amount, gross_profit_amount)
    return margin is not None and margin < threshold_pct


def is_wfs_first_available(
    previous_wfs: Decimal | None,
    current_wfs: Decimal | None,
    *,
    min_quantity: Decimal = Decimal("5"),
) -> bool:
    """ARR-03: WFS stock goes 0 → >0 (or first snapshot) and absolute value >5."""
    if current_wfs is None or current_wfs <= min_quantity:
        return False
    if previous_wfs is None:
        return True
    return previous_wfs == 0


@dataclass(frozen=True)
class NoAdsDecision:
    resolved: bool
    remind: bool
    escalate: bool
    no_ads_days: int


def evaluate_no_ads(
    *,
    sellable_date: date | None,
    data_through: date | None,
    ad_spend_sum: Decimal,
    impressions_sum: Decimal,
    ad_row_count: int,
    already_escalated: bool = False,
    max_remind_days: int = 30,
) -> NoAdsDecision:
    """ARR-04/ARR-05 decision after the sellable date (inclusive)."""
    if sellable_date is None or data_through is None or data_through < sellable_date:
        return NoAdsDecision(False, False, False, 0)
    if ad_spend_sum > 0 or impressions_sum > 0:
        return NoAdsDecision(True, False, False, 0)
    no_ads_days = (data_through - sellable_date).days + 1
    remind = no_ads_days <= max_remind_days
    escalate = no_ads_days >= 3 and ad_row_count == 0 and not already_escalated
    return NoAdsDecision(False, remind, escalate, no_ads_days)


def product_tag_labels(product_tags_json: object) -> set[str]:
    """Extract the ``label`` values from ``product_tags_json`` (JSONB array)."""
    value = product_tags_json
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return set()
    if not isinstance(value, list):
        return set()
    return {
        str(tag.get("label"))
        for tag in value
        if isinstance(tag, dict) and tag.get("label") is not None
    }


def is_variant_product(product_tags_json: object) -> bool:
    return VARIANT_PRODUCT_TAG in product_tag_labels(product_tags_json)


def is_listing_abnormal(listing_status: object) -> bool:
    """ARR-04/05 W-03: Listing 异常 follows the existing SYSTEM PROBLEM meaning."""
    return str(listing_status or "").strip().upper() == LISTING_ABNORMAL_STATUS
