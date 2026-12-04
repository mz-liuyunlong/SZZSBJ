"""Offline expression type and field-permission checks; never reads source rows."""

from __future__ import annotations

from collections.abc import Callable

from app.modules.automation.catalog import CatalogSnapshot
from app.modules.automation.computation_registry import ComputationRegistry, ValueContract
from app.modules.automation.contracts import ContractError
from app.modules.automation.expressions import (
    AggregateExpr,
    CompareExpr,
    Expr,
    FieldExpr,
    FunctionExpr,
    LiteralExpr,
    LogicExpr,
    MetricExpr,
    RelationExpr,
    VersionedRef,
)
from app.modules.automation.rule_spec import RuleSpec

FieldPermissionVerifier = Callable[[str, str], bool]
_ORDERED = frozenset({"integer", "decimal", "percent", "money", "date", "timestamp", "duration"})
_TEXT = frozenset({"string", "enum", "id"})


def _same_type(left: ValueContract, right: ValueContract) -> bool:
    return left.type == right.type and left.unit == right.unit and left.currency == right.currency


def validate_expression_semantics(
    expression: Expr,
    *,
    source_ref: VersionedRef,
    catalog: CatalogSnapshot,
    computations: ComputationRegistry,
    verify_field_permission: FieldPermissionVerifier | None,
    require_boolean: bool = False,
) -> ValueContract:
    """Reject unapproved fields/types before a rule can be considered for publication.

    The callback must consult real IAM at the caller boundary. This helper has no
    relation/aggregate execution plan, so those nodes deliberately fail closed.
    """
    if verify_field_permission is None:
        raise ContractError("FIELD_PERMISSION_VERIFIER_REQUIRED")
    if computations.catalog is not catalog:
        raise ContractError("CATALOG_MISMATCH")
    source = catalog.source(source_ref.key, source_ref.version)
    fields = {field.field_id: field for field in source.fields}
    metric_stack: set[tuple[str, int]] = set()

    def resolve(node: Expr) -> ValueContract | None:
        if isinstance(node, LiteralExpr):
            if node.type == "null":
                return None
            return ValueContract(type=node.type, unit=node.unit, currency=node.currency)
        if isinstance(node, FieldExpr):
            if node.relation_path or (
                node.source_ref is not None and node.source_ref != source_ref
            ):
                raise ContractError("RELATION_NOT_READY")
            field = fields.get(node.id)
            if field is None:
                raise ContractError("FIELD_NOT_IN_SOURCE")
            try:
                permitted = verify_field_permission(source.source_key, field.field_permission)
            except Exception:
                raise ContractError("FIELD_PERMISSION_CHECK_FAILED") from None
            if permitted is not True:
                raise ContractError("FIELD_NOT_ALLOWED")
            if field.currency_field is not None:
                raise ContractError("DYNAMIC_CURRENCY_NOT_READY")
            return ValueContract(
                type=field.type,
                nullable=field.nullable,
                unit=field.unit,
                currency=field.currency,
            )
        if isinstance(node, MetricExpr):
            if node.relation_path:
                raise ContractError("RELATION_NOT_READY")
            metric, result = computations.metric(node.key, node.version)
            if metric.root_source != source_ref:
                raise ContractError("METRIC_SOURCE_MISMATCH")
            identity = (node.key, node.version)
            if identity in metric_stack:
                raise ContractError("CYCLIC_METRIC_DEPENDENCY")
            metric_stack.add(identity)
            actual = resolve(metric.expression)
            metric_stack.remove(identity)
            if (
                actual is None
                or not _same_type(actual, result)
                or (actual.nullable and not result.nullable)
            ):
                raise ContractError("METRIC_RESULT_TYPE_MISMATCH")
            return result
        if isinstance(node, FunctionExpr):
            if node.version is None:
                raise ContractError("UNPINNED_FUNCTION_VERSION")
            signature, result = computations.function(node.name, node.version)
            if len(node.args) != len(signature.args):
                raise ContractError("FUNCTION_ARITY_MISMATCH")
            for arg, expected in zip(node.args, signature.args, strict=True):
                actual = resolve(arg)
                if actual is None:
                    if not expected.nullable:
                        raise ContractError("NULL_ARGUMENT_NOT_ALLOWED")
                elif not _same_type(actual, expected) or (
                    actual.nullable and not expected.nullable
                ):
                    raise ContractError("FUNCTION_ARGUMENT_TYPE_MISMATCH")
            return result
        if isinstance(node, LogicExpr):
            for arg in node.args:
                actual = resolve(arg)
                if actual is None or actual.type != "boolean":
                    raise ContractError("BOOLEAN_OPERAND_REQUIRED")
            return ValueContract(type="boolean")
        if isinstance(node, CompareExpr):
            left = resolve(node.left)
            if node.op in {"is_null", "is_not_null"}:
                return ValueContract(type="boolean")
            if node.op in {"in", "not_in"}:
                if (
                    left is None
                    or not isinstance(node.right, LiteralExpr)
                    or node.right.type != "list"
                ):
                    raise ContractError("LIST_REQUIRED")
                values = node.right.value
                if not isinstance(values, list) or not values:
                    raise ContractError("LIST_REQUIRED")
                item_type = type(values[0])
                if not (
                    (item_type is str and left.type in _TEXT)
                    or (item_type is int and left.type == "integer")
                    or (item_type is bool and left.type == "boolean")
                ):
                    raise ContractError("COMPARISON_TYPE_MISMATCH")
                return ValueContract(type="boolean")
            right = resolve(node.right) if node.right is not None else None
            bounds = [resolve(value) for value in node.bounds or []]
            if left is None or (right is None and not bounds):
                raise ContractError("COMPARISON_TYPE_MISMATCH")
            operands = bounds if bounds else [right]
            if any(value is None or not _same_type(left, value) for value in operands):
                raise ContractError("COMPARISON_TYPE_MISMATCH")
            if node.op in {"before", "after"}:
                if left.type not in {"date", "timestamp"}:
                    raise ContractError("COMPARISON_OPERATOR_NOT_ALLOWED")
            elif node.op in {"gt", "gte", "lt", "lte", "between"}:
                if left.type not in _ORDERED:
                    raise ContractError("COMPARISON_OPERATOR_NOT_ALLOWED")
            elif node.op in {"contains", "starts_with"}:
                if left.type not in _TEXT:
                    raise ContractError("COMPARISON_OPERATOR_NOT_ALLOWED")
            return ValueContract(type="boolean")
        if isinstance(node, (AggregateExpr, RelationExpr)):
            raise ContractError("RELATION_OR_AGGREGATE_NOT_READY")
        raise ContractError("EXPRESSION_NOT_READY")

    result = resolve(expression)
    if result is None or require_boolean and result.type != "boolean":
        raise ContractError(
            "BOOLEAN_CONDITION_REQUIRED" if require_boolean else "NULL_RESULT_NOT_READY"
        )
    return result


def validate_rule_field_semantics(
    rule: RuleSpec,
    *,
    catalog: CatalogSnapshot,
    computations: ComputationRegistry,
    verify_field_permission: FieldPermissionVerifier | None,
) -> None:
    """Validate every rule condition and detection key; not a publish decision.

    Action, trigger, recipient, relation and IAM data-scope checks remain separate
    gates. This must never be used as the sole rule publication check.
    """
    if verify_field_permission is None:
        raise ContractError("FIELD_PERMISSION_VERIFIER_REQUIRED")
    source = catalog.source(rule.root_source.key, rule.root_source.version)
    fields = {field.field_id: field for field in source.fields}
    for name in rule.detection_grain:
        field = fields.get(name)
        if field is None or field.nullable:
            raise ContractError("DETECTION_GRAIN_NOT_IN_SOURCE")
        try:
            permitted = verify_field_permission(source.source_key, field.field_permission)
        except Exception:
            raise ContractError("FIELD_PERMISSION_CHECK_FAILED") from None
        if permitted is not True:
            raise ContractError("FIELD_NOT_ALLOWED")
    conditions = [rule.scope.filter, rule.condition]
    if rule.recovery_condition is not None:
        conditions.append(rule.recovery_condition)
    conditions.extend(branch.when for branch in rule.branches)
    for condition in conditions:
        validate_expression_semantics(
            condition,
            source_ref=rule.root_source,
            catalog=catalog,
            computations=computations,
            verify_field_permission=verify_field_permission,
            require_boolean=True,
        )
