"""Synthetic, source-independent expression evaluation checks."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.modules.automation.contracts import ContractError
from app.modules.automation.evaluation import evaluate_condition
from app.modules.automation.expressions import parse_expression
from app.modules.automation.tri_state import Truth, UnknownReason


def test_shared_evaluator_keeps_missing_and_false_distinct() -> None:
    condition = parse_expression(
        {
            "kind": "compare",
            "op": "gt",
            "left": {"kind": "field", "id": "synthetic_value"},
            "right": {"kind": "literal", "type": "decimal", "value": "0"},
        }
    )
    assert (
        evaluate_condition(condition, resolve_field=lambda _field: Decimal("1")).value is Truth.TRUE
    )
    assert (
        evaluate_condition(condition, resolve_field=lambda _field: Decimal("0")).value
        is Truth.FALSE
    )
    result = evaluate_condition(condition, resolve_field=lambda _field: None)
    assert result.value is Truth.UNKNOWN
    assert result.reasons == frozenset({UnknownReason.MISSING})


def test_shared_evaluator_never_executes_unregistered_function() -> None:
    condition = parse_expression({"kind": "function", "name": "synthetic_function", "args": []})
    with pytest.raises(ContractError, match="EXPRESSION_NOT_READY"):
        evaluate_condition(condition, resolve_field=lambda _field: True)


def test_decisive_false_does_not_hide_an_unsupported_branch() -> None:
    condition = parse_expression(
        {
            "kind": "logic",
            "op": "AND",
            "args": [
                {"kind": "literal", "type": "boolean", "value": False},
                {"kind": "function", "name": "synthetic_function", "args": []},
            ],
        }
    )
    with pytest.raises(ContractError, match="EXPRESSION_NOT_READY"):
        evaluate_condition(condition, resolve_field=lambda _field: True)


def test_unsupported_operator_rejects_even_if_field_is_null() -> None:
    condition = parse_expression(
        {
            "kind": "compare",
            "op": "contains",
            "left": {"kind": "field", "id": "synthetic_value"},
            "right": {"kind": "literal", "type": "string", "value": "x"},
        }
    )
    with pytest.raises(ContractError, match="EXPRESSION_NOT_READY"):
        evaluate_condition(condition, resolve_field=lambda _field: None)


def test_ordering_a_string_is_not_a_valid_condition() -> None:
    condition = parse_expression(
        {
            "kind": "compare",
            "op": "gt",
            "left": {"kind": "field", "id": "synthetic_status"},
            "right": {"kind": "literal", "type": "string", "value": "active"},
        }
    )
    with pytest.raises(ContractError, match="EXPRESSION_NOT_READY"):
        evaluate_condition(condition, resolve_field=lambda _field: "inactive")
