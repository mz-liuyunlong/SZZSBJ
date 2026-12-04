"""Offline typed computation declarations; no provider reads or formula execution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from app.modules.automation.catalog import CatalogSnapshot
from app.modules.automation.contracts import ContractError, ContractModel, StableKey, Version
from app.modules.automation.dependency_lock import expression_nodes
from app.modules.automation.expressions import (
    CompareExpr,
    Expr,
    FunctionExpr,
    LiteralExpr,
    LogicExpr,
    MetricExpr,
    RelationExpr,
    VersionedRef,
    parse_expression,
)

ValueKind = Literal[
    "boolean",
    "integer",
    "decimal",
    "percent",
    "money",
    "string",
    "enum",
    "id",
    "date",
    "timestamp",
    "duration",
    "list",
]


class ValueContract(ContractModel):
    type: ValueKind
    nullable: bool = False
    unit: StableKey | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None

    @model_validator(mode="after")
    def validate_unit(self) -> ValueContract:
        if self.type == "money" and self.currency is None:
            raise ValueError("MONEY_CURRENCY_REQUIRED")
        if self.type != "money" and self.currency is not None:
            raise ValueError("UNEXPECTED_CURRENCY")
        if self.type == "percent" and self.unit not in {"ratio", "percentage_point"}:
            raise ValueError("PERCENT_UNIT_REQUIRED")
        if self.type not in {"integer", "decimal", "percent", "money", "duration"} and self.unit:
            raise ValueError("UNEXPECTED_UNIT")
        return self


class FunctionInput(ContractModel):
    args: list[ValueContract] = Field(max_length=16)
    deterministic: Literal[True]
    max_cost: Annotated[int, Field(ge=1, le=1000)]


class MetricInput(ContractModel):
    root_source: VersionedRef
    grain: list[StableKey] = Field(min_length=1, max_length=16)
    expression: Expr

    @model_validator(mode="after")
    def validate_grain(self) -> MetricInput:
        if len(set(self.grain)) != len(self.grain):
            raise ValueError("DUPLICATE_GRAIN")
        return self


class TriggerInput(ContractModel):
    type: Literal[
        "schedule",
        "data_published",
        "task_completed",
        "record_created",
        "state_changed",
        "field_changed",
        "registered_external_event",
        "deadline",
        "sustained",
        "stale",
    ]
    source_ref: VersionedRef | None = None
    event_key: StableKey | None = None
    event_version: Version | None = None
    field_ids: list[StableKey] = Field(default_factory=list, max_length=16)
    max_cost: Annotated[int, Field(ge=1, le=1000)]

    @model_validator(mode="after")
    def validate_trigger_shape(self) -> TriggerInput:
        event_types = {
            "data_published",
            "task_completed",
            "record_created",
            "state_changed",
            "field_changed",
            "registered_external_event",
        }
        if self.type in event_types and (
            self.source_ref is None or self.event_key is None or self.event_version is None
        ):
            raise ValueError("EVENT_TRIGGER_SOURCE_REQUIRED")
        if self.type in {"deadline", "sustained", "stale"} and self.source_ref is None:
            raise ValueError("TEMPORAL_TRIGGER_SOURCE_REQUIRED")
        if self.type in {"state_changed", "field_changed"} and not self.field_ids:
            raise ValueError("CHANGED_FIELDS_REQUIRED")
        if self.type not in {"state_changed", "field_changed"} and self.field_ids:
            raise ValueError("UNEXPECTED_CHANGED_FIELDS")
        if self.type not in event_types and (
            self.event_key is not None or self.event_version is not None
        ):
            raise ValueError("UNEXPECTED_EVENT_KEY")
        if len(set(self.field_ids)) != len(self.field_ids):
            raise ValueError("DUPLICATE_CHANGED_FIELD")
        return self


@dataclass(frozen=True, slots=True)
class ComputationRegistry:
    """Reparse exact versions on access so nested contract mutation fails closed."""

    catalog: CatalogSnapshot
    function_refs: frozenset[tuple[str, int]]
    metric_refs: frozenset[tuple[str, int]]
    trigger_refs: frozenset[tuple[str, int]]

    def function(self, key: str, version: int) -> tuple[FunctionInput, ValueContract]:
        if (key, version) not in self.function_refs:
            raise ContractError("CAPABILITY_NOT_READY")
        entry = self.catalog.extension("function", key, version)
        return (
            FunctionInput.model_validate(entry.input_contract),
            ValueContract.model_validate(entry.output_contract),
        )

    def metric(self, key: str, version: int) -> tuple[MetricInput, ValueContract]:
        if (key, version) not in self.metric_refs:
            raise ContractError("CAPABILITY_NOT_READY")
        entry = self.catalog.extension("metric", key, version)
        metric = MetricInput.model_validate(entry.input_contract)
        self.catalog.source(metric.root_source.key, metric.root_source.version)
        return (
            metric,
            ValueContract.model_validate(entry.output_contract),
        )

    def trigger(self, key: str, version: int) -> TriggerInput:
        if (key, version) not in self.trigger_refs:
            raise ContractError("CAPABILITY_NOT_READY")
        entry = self.catalog.extension("trigger", key, version)
        trigger = TriggerInput.model_validate(entry.input_contract)
        if trigger.source_ref is not None:
            self.catalog.source(trigger.source_ref.key, trigger.source_ref.version)
        return trigger


def _compatible(actual: ValueContract | None, expected: ValueContract) -> bool:
    if actual is None:
        return True  # Field/aggregate types require the later source-aware compiler.
    return (
        actual.type == expected.type
        and actual.unit == expected.unit
        and actual.currency == expected.currency
        and (not actual.nullable or expected.nullable)
    )


def _known_type(
    expr: Expr,
    functions: Mapping[tuple[str, int], tuple[FunctionInput, ValueContract]],
    metrics: Mapping[tuple[str, int], tuple[MetricInput, ValueContract]],
) -> ValueContract | None:
    if isinstance(expr, LiteralExpr):
        if expr.type == "null":
            return None
        return ValueContract(type=expr.type, unit=expr.unit, currency=expr.currency)
    if isinstance(expr, MetricExpr):
        return metrics[(expr.key, expr.version)][1]
    if isinstance(expr, FunctionExpr):
        if expr.version is None:
            raise ContractError("UNPINNED_FUNCTION_VERSION")
        signature, result = functions[(expr.name, expr.version)]
        if len(expr.args) != len(signature.args):
            raise ContractError("FUNCTION_ARITY_MISMATCH")
        for arg, expected in zip(expr.args, signature.args, strict=True):
            if isinstance(arg, LiteralExpr) and arg.type == "null" and not expected.nullable:
                raise ContractError("NULL_ARGUMENT_NOT_ALLOWED")
            if not _compatible(_known_type(arg, functions, metrics), expected):
                raise ContractError("FUNCTION_ARGUMENT_TYPE_MISMATCH")
        return result
    if isinstance(expr, (CompareExpr, LogicExpr, RelationExpr)):
        return ValueContract(type="boolean")
    return None


def build_computation_registry(catalog: CatalogSnapshot) -> ComputationRegistry:
    """Validate function signatures and metric DAGs without executing any code.

    Catalog admission verifies approved, allowlisted descriptors at the caller
    boundary. This helper cannot grant field access or publish a metric.
    """
    functions: dict[tuple[str, int], tuple[FunctionInput, ValueContract]] = {}
    metrics: dict[tuple[str, int], tuple[MetricInput, ValueContract]] = {}
    triggers: dict[tuple[str, int], TriggerInput] = {}
    if len(catalog.extensions) > 500:
        raise ContractError("COMPUTATION_REGISTRY_LIMIT")
    for kind, key, version in catalog.extensions:
        if kind not in {"function", "metric", "trigger"}:
            continue
        descriptor = catalog.extension(kind, key, version)
        if kind == "function":
            functions[(key, version)] = (
                FunctionInput.model_validate(descriptor.input_contract),
                ValueContract.model_validate(descriptor.output_contract),
            )
        elif kind == "metric":
            payload: JsonValue = descriptor.input_contract
            if not isinstance(payload, dict) or "expression" not in payload:
                raise ContractError("METRIC_EXPRESSION_REQUIRED")
            parse_expression(payload["expression"])
            metrics[(key, version)] = (
                MetricInput.model_validate(payload),
                ValueContract.model_validate(descriptor.output_contract),
            )
        else:
            trigger = TriggerInput.model_validate(descriptor.input_contract)
            output = ValueContract.model_validate(descriptor.output_contract)
            if output.type != "boolean" or output.nullable:
                raise ContractError("TRIGGER_OUTPUT_MUST_BE_BOOLEAN")
            if trigger.source_ref is not None:
                source = catalog.source(trigger.source_ref.key, trigger.source_ref.version)
                if trigger.event_key is not None and (
                    trigger.event_key,
                    trigger.event_version,
                ) not in {(event.event_key, event.version) for event in source.events}:
                    raise ContractError("TRIGGER_EVENT_NOT_IN_SOURCE")
                fields = {field.field_id for field in source.fields}
                if any(field_id not in fields for field_id in trigger.field_ids):
                    raise ContractError("TRIGGER_FIELD_NOT_IN_SOURCE")
            triggers[(key, version)] = trigger

    edges: dict[tuple[str, int], set[tuple[str, int]]] = {}
    for identity, (metric, _) in metrics.items():
        source = catalog.source(metric.root_source.key, metric.root_source.version)
        fields = {field.field_id: field for field in source.fields}
        if any(name not in fields or fields[name].nullable for name in metric.grain):
            raise ContractError("METRIC_GRAIN_NOT_IN_SOURCE")
        required: set[tuple[str, int]] = set()
        versions: dict[str, int] = {}
        for node in expression_nodes(metric.expression):
            if isinstance(node, MetricExpr):
                previous = versions.setdefault(node.key, node.version)
                if previous != node.version:
                    raise ContractError("CONFLICTING_METRIC_VERSION")
                catalog.extension("metric", node.key, node.version)
                required.add((node.key, node.version))
            elif isinstance(node, FunctionExpr):
                if node.version is None:
                    raise ContractError("UNPINNED_FUNCTION_VERSION")
                catalog.extension("function", node.name, node.version)
                signature = functions[(node.name, node.version)][0]
                if len(node.args) != len(signature.args):
                    raise ContractError("FUNCTION_ARITY_MISMATCH")
        edges[identity] = required

    for metric, expected in metrics.values():
        if isinstance(metric.expression, LiteralExpr) and metric.expression.type == "null":
            raise ContractError("METRIC_RESULT_TYPE_MISMATCH")
        if not _compatible(_known_type(metric.expression, functions, metrics), expected):
            raise ContractError("METRIC_RESULT_TYPE_MISMATCH")

    visiting: set[tuple[str, int]] = set()
    visited: set[tuple[str, int]] = set()

    def visit(identity: tuple[str, int], depth: int) -> None:
        if depth > 16 or len(visited) + len(visiting) > 500:
            raise ContractError("METRIC_DAG_LIMIT")
        if identity in visiting:
            raise ContractError("CYCLIC_METRIC_DEPENDENCY")
        if identity in visited:
            return
        visiting.add(identity)
        for required in edges[identity]:
            visit(required, depth + 1)
        visiting.remove(identity)
        visited.add(identity)

    for identity in metrics:
        visit(identity, 1)
    return ComputationRegistry(
        catalog=catalog,
        function_refs=frozenset(functions),
        metric_refs=frozenset(metrics),
        trigger_refs=frozenset(triggers),
    )
