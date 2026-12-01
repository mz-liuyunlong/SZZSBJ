"""Pure syntax validation tests; no catalog or business authorization."""

import pytest
from pydantic import ValidationError

from app.modules.automation.contracts import ContractError
from app.modules.automation.expressions import EXPRESSION_ADAPTER, parse_expression


def literal(kind, value, **extra):
    return {"kind": "literal", "type": kind, "value": value, **extra}


def test_nested_comparison_and_function():
    raw = {
        "kind": "logic",
        "op": "AND",
        "args": [
            {
                "kind": "compare",
                "op": "lt",
                "left": {"kind": "field", "id": "received"},
                "right": {"kind": "field", "id": "quantity"},
            },
            {
                "kind": "compare",
                "op": "gt",
                "left": {
                    "kind": "function",
                    "name": "elapsed_days",
                    "args": [{"kind": "field", "id": "due_at"}],
                },
                "right": literal("integer", 3),
            },
        ],
    }
    assert parse_expression(raw).kind == "logic"
    assert "$defs" in EXPRESSION_ADAPTER.json_schema()


@pytest.mark.parametrize(
    "raw",
    [
        literal("integer", True),
        literal("boolean", 1),
        literal("money", "3.14"),
        literal("percent", "60"),
        literal("decimal", "NaN"),
        literal("list", [1, True]),
        literal("date", "2026-02-30"),
        literal("timestamp", "2026-01-01T00:00:00"),
        {"kind": "sql", "value": "SELECT 1"},
        {"kind": "field", "id": "qty", "sql": "SELECT 1"},
        {"kind": "logic", "op": "NOT", "args": []},
        {"kind": "compare", "op": "between", "left": literal("integer", 3)},
        {
            "kind": "compare",
            "op": "is_null",
            "left": literal("integer", 3),
            "right": literal("null", None),
        },
        {
            "kind": "compare",
            "op": "in",
            "left": literal("integer", 3),
            "right": literal("integer", 3),
        },
    ],
)
def test_invalid_syntax(raw):
    with pytest.raises((ContractError, ValidationError)):
        parse_expression(raw)


def test_empty_scope_is_only_allowed_at_root():
    empty = {"kind": "logic", "op": "AND", "args": []}
    with pytest.raises(ContractError, match="EMPTY_LOGIC"):
        parse_expression(empty)
    assert parse_expression(empty, scope_filter=True).kind == "logic"
    with pytest.raises(ContractError, match="EMPTY_LOGIC"):
        parse_expression({"kind": "logic", "op": "OR", "args": [empty]}, scope_filter=True)


def test_depth_and_node_budgets():
    value = literal("boolean", True)
    for _ in range(8):
        value = {"kind": "logic", "op": "NOT", "args": [value]}
    with pytest.raises(ContractError, match="EXPRESSION_COMPLEXITY_LIMIT"):
        parse_expression(value)
    with pytest.raises(ContractError, match="EXPRESSION_COMPLEXITY_LIMIT"):
        parse_expression(
            {"kind": "logic", "op": "AND", "args": [literal("boolean", True)] * 100}
        )


def test_valid_literals():
    assert parse_expression(literal("money", "10.25", currency="USD")).kind == "literal"
    assert parse_expression(literal("percent", "0.6", unit="ratio")).kind == "literal"
    assert parse_expression(literal("timestamp", "2026-12-01T00:00:00Z")).kind == "literal"
