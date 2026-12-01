"""Offline rule cost accounting; approved limits must be supplied by the caller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.modules.automation.computation_registry import ComputationRegistry
from app.modules.automation.contracts import ContractError
from app.modules.automation.dependency_lock import expression_nodes
from app.modules.automation.expressions import Expr, FunctionExpr, MetricExpr
from app.modules.automation.rule_spec import RuleSpec


@dataclass(frozen=True, slots=True)
class StaticCost:
    expression_nodes: int
    function_cost: int
    metric_expansions: int


@dataclass(frozen=True, slots=True)
class ApprovedCostCaps:
    """No defaults: D06 resource limits need authoritative approval upstream."""

    expression_nodes: int
    function_cost: int
    metric_expansions: int
    approval_ref: str

    def __post_init__(self) -> None:
        if (
            min(self.expression_nodes, self.function_cost, self.metric_expansions) < 1
            or not self.approval_ref.strip()
        ):
            raise ContractError("INVALID_COST_CAP")


def estimate_static_rule_cost(rule: RuleSpec, computations: ComputationRegistry) -> StaticCost:
    """Count conservative source-independent work, including transitive metrics.

    This is not a scan/fanout, duration or delivery estimate; it cannot authorize
    publication. Metric DAG admission is required before this function is called.
    """
    roots = [rule.scope.filter, rule.condition]
    if rule.recovery_condition is not None:
        roots.append(rule.recovery_condition)
    roots.extend(branch.when for branch in rule.branches)
    nodes = 0
    function_cost = 0
    metric_expansions = 0

    def visit(root: Expr, metric_path: frozenset[tuple[str, int]]) -> None:
        nonlocal nodes, function_cost, metric_expansions
        for node in expression_nodes(root):
            nodes += 1
            if nodes > 100_000:
                raise ContractError("STATIC_COST_COMPLEXITY_LIMIT")
            if isinstance(node, FunctionExpr):
                if node.version is None:
                    raise ContractError("UNPINNED_FUNCTION_VERSION")
                signature, _ = computations.function(node.name, node.version)
                function_cost += signature.max_cost
            elif isinstance(node, MetricExpr):
                identity = (node.key, node.version)
                if identity in metric_path:
                    raise ContractError("CYCLIC_METRIC_DEPENDENCY")
                metric, _ = computations.metric(node.key, node.version)
                if metric.root_source != rule.root_source:
                    raise ContractError("METRIC_SOURCE_MISMATCH")
                metric_expansions += 1
                visit(metric.expression, metric_path | {identity})

    for root in roots:
        visit(root, frozenset())
    return StaticCost(
        expression_nodes=nodes,
        function_cost=function_cost,
        metric_expansions=metric_expansions,
    )


def enforce_static_cost(
    cost: StaticCost,
    *,
    caps: ApprovedCostCaps | None,
    verify_approval: Callable[[ApprovedCostCaps], bool] | None,
) -> None:
    """Fail closed until a separately approved D06 limit set is available."""
    if caps is None or verify_approval is None:
        raise ContractError("COST_CAP_APPROVAL_REQUIRED")
    try:
        permitted = verify_approval(caps)
    except Exception:
        raise ContractError("COST_CAP_APPROVAL_CHECK_FAILED") from None
    if permitted is not True:
        raise ContractError("COST_CAP_NOT_APPROVED")
    if (
        cost.expression_nodes > caps.expression_nodes
        or cost.function_cost > caps.function_cost
        or cost.metric_expansions > caps.metric_expansions
    ):
        raise ContractError("RULE_STATIC_COST_LIMIT")
