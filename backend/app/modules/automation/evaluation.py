"""Pure, fail-closed evaluation of the currently supported expression subset."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from app.modules.automation.contracts import ContractError
from app.modules.automation.expressions import (
    CompareExpr,
    Expr,
    FieldExpr,
    LiteralExpr,
    LogicExpr,
)
from app.modules.automation.rule_spec import RuleSpec
from app.modules.automation.tri_state import (
    FALSE,
    TRUE,
    Truth,
    TruthResult,
    UnknownReason,
    tri_logic,
    tri_not,
    unknown,
)

FieldResolver = Callable[[str], object]
_SUPPORTED_COMPARE_OPS = frozenset(
    {
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "between",
        "is_null",
        "is_not_null",
        "in",
        "not_in",
        "contains",
        "starts_with",
        "before",
        "after",
    }
)


def _value(node: Expr, resolve_field: FieldResolver) -> object:
    if isinstance(node, FieldExpr):
        if node.relation_path or node.source_ref is not None:
            raise ContractError("RELATION_NOT_READY")
        return resolve_field(node.id)
    if isinstance(node, LiteralExpr):
        if node.type in {"decimal", "percent", "money"}:
            return Decimal(node.value)
        if node.type == "date":
            return date.fromisoformat(node.value)
        if node.type == "timestamp":
            return datetime.fromisoformat(node.value)
        if node.type == "list":
            return tuple(node.value)
        if node.type == "duration":
            return node.value
        if node.type in {"null", "integer", "boolean", "string", "enum", "id"}:
            return node.value
    raise ContractError("EXPRESSION_NOT_READY")


def _compare(node: CompareExpr, resolve_field: FieldResolver) -> TruthResult:
    if node.op not in _SUPPORTED_COMPARE_OPS:
        raise ContractError("EXPRESSION_NOT_READY")
    left = _value(node.left, resolve_field)
    if node.op == "is_null":
        return TRUE if left is None else FALSE
    if node.op == "is_not_null":
        return FALSE if left is None else TRUE
    right = _value(node.right, resolve_field) if node.right is not None else None
    bounds = tuple(_value(bound, resolve_field) for bound in node.bounds or ())
    if node.op in {"in", "not_in"}:
        if not isinstance(node.right, LiteralExpr) or node.right.type != "list":
            raise ContractError("LIST_REQUIRED")
        if left is None:
            return unknown(UnknownReason.MISSING)
        if not isinstance(right, tuple) or any(type(item) is not type(left) for item in right):
            return unknown(UnknownReason.INVALID)
        present = left in right
        return TRUE if present == (node.op == "in") else FALSE
    operands = bounds if bounds else (right,)
    if left is None or any(value is None for value in operands):
        return unknown(UnknownReason.MISSING)
    if any(type(left) is not type(value) for value in operands):
        return unknown(UnknownReason.INVALID)
    if node.op in {"gt", "gte", "lt", "lte", "between", "before", "after"} and type(left) not in {
        int,
        Decimal,
        date,
        datetime,
    }:
        raise ContractError("EXPRESSION_NOT_READY")
    if node.op in {"before", "after"} and type(left) not in {date, datetime}:
        raise ContractError("EXPRESSION_NOT_READY")
    if node.op in {"contains", "starts_with"} and type(left) is not str:
        raise ContractError("EXPRESSION_NOT_READY")
    try:
        result = {
            "eq": lambda: left == right,
            "ne": lambda: left != right,
            "gt": lambda: left > right,
            "gte": lambda: left >= right,
            "lt": lambda: left < right,
            "lte": lambda: left <= right,
            "between": lambda: bounds[0] <= left <= bounds[1],
            "before": lambda: left < right,
            "after": lambda: left > right,
            "contains": lambda: right in left,
            "starts_with": lambda: left.startswith(right),
        }[node.op]()
    except (KeyError, TypeError, ValueError):
        raise ContractError("EXPRESSION_NOT_READY") from None
    return TRUE if result else FALSE


def evaluate_condition(expression: Expr, *, resolve_field: FieldResolver) -> TruthResult:
    """Evaluate without business reads or actions; unknown is never coerced to false.

    Compilation and field authorization remain caller obligations. Unsupported
    operators, relations, functions, metrics and aggregates reject explicitly.
    """
    if isinstance(expression, LogicExpr):
        if expression.op == "NOT":
            return tri_not(evaluate_condition(expression.args[0], resolve_field=resolve_field))
        return tri_logic(
            expression.op,
            (evaluate_condition(child, resolve_field=resolve_field) for child in expression.args),
        )
    if isinstance(expression, CompareExpr):
        return _compare(expression, resolve_field)
    if isinstance(expression, LiteralExpr) and expression.type == "boolean":
        return TRUE if expression.value else FALSE
    raise ContractError("EXPRESSION_NOT_READY")


@dataclass(frozen=True, slots=True)
class BranchPlan:
    """Safe aggregate decision only; never contains recipients or send instructions."""

    result: TruthResult
    branch_keys: tuple[str, ...] = ()
    enter_action_keys: tuple[str, ...] = ()


def plan_rule_branches(rule: RuleSpec, *, resolve_field: FieldResolver) -> BranchPlan:
    """Select deterministic enter actions; uncertainty blocks the whole plan.

    This pure helper does not authorize a rule, read data, or execute an action.
    Publication must separately validate dependencies, permissions and costs.
    """
    condition = evaluate_condition(rule.condition, resolve_field=resolve_field)
    if condition.value is not Truth.TRUE:
        return BranchPlan(condition)
    selected = []
    unknown_reasons = set()
    # Equal priorities retain the explicit order of branches in the rule.
    for _, branch in sorted(enumerate(rule.branches), key=lambda pair: (pair[1].priority, pair[0])):
        result = evaluate_condition(branch.when, resolve_field=resolve_field)
        if result.value is Truth.UNKNOWN:
            unknown_reasons.update(result.reasons)
            continue
        if result.value is Truth.TRUE:
            selected.append(branch)
            if rule.branch_mode == "first_match":
                break
    if unknown_reasons:
        # A higher-priority unknown might win first_match. In all_match, the
        # selected action set could still change. Neither is safe to execute.
        return BranchPlan(TruthResult(Truth.UNKNOWN, frozenset(unknown_reasons)))
    return BranchPlan(
        TRUE if selected else FALSE,
        tuple(branch.key for branch in selected),
        tuple(
            action.key
            for branch in selected
            for action in branch.actions
            if action.parameters.get("phase", "enter") == "enter"
        ),
    )
