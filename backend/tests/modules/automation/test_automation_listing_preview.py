"""Synthetic conditions for the approved B01 Listing preview field subset."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.modules.automation.contracts import ContractError
from app.modules.automation.expressions import parse_expression
from app.modules.automation.listing_preview import (
    _validate_preview_expression,
    evaluate_listing_condition,
)
from app.modules.automation.tri_state import Truth, UnknownReason
from app.modules.data_pages.automation_listing_source import ListingSnapshot


def _row(quantity: Decimal | None, status: str | None = "active") -> ListingSnapshot:
    return ListingSnapshot(
        "synthetic-store",
        "synthetic-item",
        status,
        quantity,
        datetime(2026, 1, 15, tzinfo=UTC),
    )


def _quantity_at_least_one():
    return parse_expression(
        {
            "kind": "compare",
            "op": "gte",
            "left": {"kind": "field", "id": "wfs_available_quantity"},
            "right": {"kind": "literal", "type": "decimal", "value": "1"},
        }
    )


def test_quantity_condition_preserves_missing_and_uses_decimal() -> None:
    expression = _quantity_at_least_one()
    assert evaluate_listing_condition(expression, _row(Decimal("1.0000"))).value is Truth.TRUE
    assert evaluate_listing_condition(expression, _row(Decimal("0"))).value is Truth.FALSE
    result = evaluate_listing_condition(expression, _row(None))
    assert result.value is Truth.UNKNOWN
    assert result.reasons == frozenset({UnknownReason.MISSING})


def test_status_and_null_condition_do_not_infer_inventory() -> None:
    expression = parse_expression(
        {
            "kind": "logic",
            "op": "AND",
            "args": [
                {
                    "kind": "compare",
                    "op": "eq",
                    "left": {"kind": "field", "id": "listing_status"},
                    "right": {"kind": "literal", "type": "string", "value": "active"},
                },
                {
                    "kind": "compare",
                    "op": "is_null",
                    "left": {"kind": "field", "id": "wfs_available_quantity"},
                },
            ],
        }
    )
    assert evaluate_listing_condition(expression, _row(None)).value is Truth.TRUE
    assert evaluate_listing_condition(expression, _row(Decimal("1"))).value is Truth.FALSE


def test_unapproved_fields_and_unimplemented_operations_fail_closed() -> None:
    for field in ("title", "sale_price_amount", "item_id"):
        expression = parse_expression(
            {
                "kind": "compare",
                "op": "is_null",
                "left": {"kind": "field", "id": field},
            }
        )
        with pytest.raises(ContractError, match="LISTING_PREVIEW_FIELD_NOT_ALLOWED"):
            evaluate_listing_condition(expression, _row(None))
    expression = parse_expression(
        {
            "kind": "compare",
            "op": "contains",
            "left": {"kind": "field", "id": "listing_status"},
            "right": {"kind": "literal", "type": "string", "value": "a"},
        }
    )
    with pytest.raises(ContractError, match="LISTING_PREVIEW_EXPRESSION_UNSUPPORTED"):
        _validate_preview_expression(expression)


def test_type_mismatch_is_unknown_not_a_false_match() -> None:
    expression = parse_expression(
        {
            "kind": "compare",
            "op": "gt",
            "left": {"kind": "field", "id": "wfs_available_quantity"},
            "right": {"kind": "literal", "type": "integer", "value": 1},
        }
    )
    result = evaluate_listing_condition(expression, _row(Decimal("2")))
    assert result.value is Truth.UNKNOWN
    assert result.reasons == frozenset({UnknownReason.INVALID})


def test_preview_rejects_unapproved_operator_and_type_before_read() -> None:
    for field, operation, literal_type, value in (
        ("listing_status", "gt", "string", "active"),
        ("wfs_available_quantity", "gte", "integer", 1),
        ("title", "eq", "string", "synthetic"),
    ):
        expression = parse_expression(
            {
                "kind": "compare",
                "op": operation,
                "left": {"kind": "field", "id": field},
                "right": {"kind": "literal", "type": literal_type, "value": value},
            }
        )
        with pytest.raises(ContractError):
            _validate_preview_expression(expression)
