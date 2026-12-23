"""Field-permission matrix for approval read payloads.

Covers the existing permission keys only: product-management purchase/logistics
cost, existing legacy cost grant, order-profit gross-profit/profit-margin and
the superadmin wildcard.
"""

from __future__ import annotations

import pytest

from app.core.auth import Principal
from app.modules.approvals.sensitive_fields import (
    LOGISTICS_COST_PERMISSION,
    PURCHASE_COST_PERMISSION,
    approval_field_access,
    redact_sensitive_fields,
)

PURCHASE = PURCHASE_COST_PERMISSION
LOGISTICS = LOGISTICS_COST_PERMISSION
LEGACY = "products:cost:read"
GROSS = "field:sales:order-profit:gross-profit"
MARGIN = "field:sales:order-profit:profit-margin"


def _principal(*permissions: str) -> Principal:
    return Principal(user_id="synthetic-user", permissions=frozenset(permissions))


def _payload() -> dict:
    return {
        "unit_purchase_cost_cny": "12.34",
        "purchase_details": {
            "purchase_kind": "initial",
            "amount": "123.40",
            "analysis": {
                "sellingPrice": 29.99,
                "grossMarginPct": 24.3,
                "roi": 1.42,
                "acosPct": 20.0,
                "adSpend": 12.0,
                "adSales": 50.0,
            },
        },
        "purchase_read": {
            "unit_purchase_cost_cny": "12.34",
            "listing": {
                "listing": {
                    "sale_price_amount": "29.99",
                    "wfs_fee_amount": "1.50",
                    "ad_spend_30d_amount": "3.0",
                },
                "facts": {
                    "roi": "1.2",
                    "gross_margin_pct": "20.0",
                    "profit_usd": "5.0",
                    "ad_spend_usd": "3.0",
                    "sales_amount_usd": "100.0",
                },
                "evaluation": {"dimensions": {"profit": "8.0"}},
            },
            "daily": {
                "status": "scored",
                "rows": [
                    {
                        "profit_usd": "5.0",
                        "margin_pct": "20.0",
                        "roi": "1.2",
                        "invested_usd": "10.0",
                        "ad_spend_usd": "3.0",
                        "sales_amount_usd": "100.0",
                    }
                ],
                "totals": {"profit_usd": "5.0", "margin_pct": "20.0", "roi": "1.2"},
            },
        },
        "clearance_details": {"inventory_cost_usd": 100.0, "requested_qty": 3},
    }


def _value(payload: dict, path: tuple[str, ...]):
    node = payload
    for key in path:
        node = node[key]
    return node


@pytest.mark.parametrize(
    ("permissions", "purchase", "logistics", "gross", "margin"),
    [
        ((), False, False, False, False),
        ((PURCHASE,), True, False, False, False),
        ((LOGISTICS,), False, True, False, False),
        ((PURCHASE, LOGISTICS), True, True, False, False),
        ((GROSS,), False, False, True, False),
        ((MARGIN,), False, False, False, False),
        ((GROSS, MARGIN), False, False, True, True),
        ((LEGACY,), True, True, False, False),
        (("*",), True, True, True, True),
    ],
)
def test_approval_field_access_matrix(permissions, purchase, logistics, gross, margin):
    access = approval_field_access(_principal(*permissions))
    assert access.purchase_cost is purchase
    assert access.logistics_cost is logistics
    assert access.gross_profit is gross
    assert access.profit_margin is margin


@pytest.mark.parametrize(
    (
        "permissions",
        "purchase_cost_visible",
        "logistics_cost_visible",
        "margin_visible",
        "profit_visible",
    ),
    [
        ((), False, False, False, False),
        ((PURCHASE,), True, False, False, False),
        ((LOGISTICS,), False, True, False, False),
        ((PURCHASE, LOGISTICS), True, True, False, False),
        ((GROSS,), False, False, False, True),
        ((GROSS, MARGIN), False, False, True, True),
        (("*",), True, True, True, True),
    ],
)
def test_redaction_matrix(
    permissions, purchase_cost_visible, logistics_cost_visible, margin_visible, profit_visible
):
    redacted = redact_sensitive_fields(_payload(), approval_field_access(_principal(*permissions)))

    assert (_value(redacted, ("unit_purchase_cost_cny",)) is not None) is purchase_cost_visible
    assert (
        _value(redacted, ("purchase_read", "unit_purchase_cost_cny")) is not None
    ) is purchase_cost_visible
    assert (_value(redacted, ("purchase_details", "amount")) is not None) is purchase_cost_visible
    assert (
        _value(redacted, ("purchase_read", "listing", "listing", "wfs_fee_amount")) is not None
    ) is logistics_cost_visible
    assert (
        _value(redacted, ("purchase_read", "listing", "facts", "gross_margin_pct")) is not None
    ) is margin_visible
    assert (
        _value(redacted, ("purchase_details", "analysis", "grossMarginPct")) is not None
    ) is margin_visible
    assert (
        _value(redacted, ("purchase_read", "daily", "totals", "roi")) is not None
    ) is margin_visible
    assert (
        _value(redacted, ("purchase_read", "listing", "facts", "profit_usd")) is not None
    ) is profit_visible
    assert (
        _value(redacted, ("purchase_details", "analysis", "adSpend")) is not None
    ) is profit_visible
    assert (_value(redacted, ("clearance_details", "inventory_cost_usd")) is not None) is (
        purchase_cost_visible and logistics_cost_visible
    )
    # Non-sensitive fields are untouched.
    assert _value(redacted, ("purchase_read", "listing", "listing", "sale_price_amount")) == "29.99"
    assert _value(redacted, ("clearance_details", "requested_qty")) == 3


def test_redaction_does_not_mutate_input_and_handles_none():
    source = _payload()
    copy = redact_sensitive_fields(source, approval_field_access(_principal()))
    assert source["unit_purchase_cost_cny"] == "12.34"  # original unchanged
    assert copy["unit_purchase_cost_cny"] is None
    assert redact_sensitive_fields(None, approval_field_access(_principal())) is None
