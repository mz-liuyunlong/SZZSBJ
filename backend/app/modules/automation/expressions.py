"""Bounded, declarative expression syntax. No evaluation or data access."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, model_validator

from app.modules.automation.contracts import (
    ContractError,
    ContractModel,
    StableKey,
    Version,
    canonical_json,
)


class VersionedRef(ContractModel):
    key: StableKey
    version: Version


class LiteralExpr(ContractModel):
    kind: Literal["literal"]
    type: Literal[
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
        "null",
    ]
    value: JsonValue
    unit: StableKey | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None

    @model_validator(mode="after")
    def validate_value(self) -> LiteralExpr:
        value = self.value
        if self.type == "boolean":
            valid = type(value) is bool
        elif self.type == "integer":
            valid = type(value) is int
        elif self.type in {"decimal", "percent", "money"}:
            valid = isinstance(value, str) and bool(
                re.fullmatch(r"-?(?:0|[1-9][0-9]{0,37})(?:\.[0-9]{1,18})?", value)
            )
            if valid and isinstance(value, str):
                valid = Decimal(value).is_finite()
            if self.type == "money":
                valid = valid and self.currency is not None
            if self.type == "percent":
                valid = valid and self.unit in {"ratio", "percentage_point"}
        elif self.type == "null":
            valid = value is None
        elif self.type == "list":
            valid = (
                isinstance(value, list)
                and 0 < len(value) <= 100
                and all(
                    type(item) in (str, int, bool) and type(item) is type(value[0])
                    for item in value
                )
            )
        elif self.type == "duration":
            valid = type(value) is int and value >= 0 and self.unit is not None
        else:
            valid = isinstance(value, str) and len(value) <= 4096
            if valid and isinstance(value, str):
                if self.type == "date":
                    valid = date.fromisoformat(value).isoformat() == value
                elif self.type == "timestamp":
                    valid = datetime.fromisoformat(value).utcoffset() is not None
                elif self.type in {"id", "enum"}:
                    valid = bool(value.strip())
        if not valid or (self.currency is not None and self.type != "money"):
            raise ValueError("INVALID_LITERAL")
        return self


class FieldExpr(ContractModel):
    kind: Literal["field"]
    id: StableKey
    relation_path: list[StableKey] = Field(default_factory=list, max_length=2)
    source_ref: VersionedRef | None = None


class MetricExpr(VersionedRef):
    kind: Literal["metric"]
    relation_path: list[StableKey] = Field(default_factory=list, max_length=2)


class CompareExpr(ContractModel):
    kind: Literal["compare"]
    op: Literal[
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "between",
        "in",
        "not_in",
        "contains",
        "starts_with",
        "is_null",
        "is_not_null",
        "before",
        "after",
    ]
    left: Expr
    right: Expr | None = None
    bounds: list[Expr] | None = Field(default=None, min_length=2, max_length=2)

    @model_validator(mode="after")
    def validate_operands(self) -> CompareExpr:
        if self.op == "between":
            valid = self.bounds is not None and self.right is None
        elif self.op in {"is_null", "is_not_null"}:
            valid = self.right is None and self.bounds is None
        else:
            valid = self.right is not None and self.bounds is None
        if not valid:
            raise ValueError("INVALID_OPERANDS")
        if self.op in {"in", "not_in"} and isinstance(self.right, LiteralExpr):
            if self.right.type != "list":
                raise ValueError("LIST_REQUIRED")
        return self


class LogicExpr(ContractModel):
    kind: Literal["logic"]
    op: Literal["AND", "OR", "NOT"]
    args: list[Expr] = Field(max_length=100)

    @model_validator(mode="after")
    def validate_arity(self) -> LogicExpr:
        if self.op == "NOT" and len(self.args) != 1:
            raise ValueError("NOT_REQUIRES_ONE_OPERAND")
        if not self.args and self.op != "AND":
            raise ValueError("EMPTY_LOGIC")
        return self


class FunctionExpr(ContractModel):
    kind: Literal["function"]
    name: StableKey
    version: Version | None = None
    args: list[Expr] = Field(max_length=16)


class AggregateExpr(ContractModel):
    kind: Literal["aggregate"]
    op: Literal["count", "distinct_count", "sum", "avg", "min", "max", "exists", "all"]
    input: Expr
    grain: list[StableKey] = Field(min_length=1, max_length=16)
    distinct_keys: list[StableKey] = Field(min_length=1, max_length=16)
    window: dict[str, JsonValue] | None = None
    filter: Expr | None = None
    relation_path: list[StableKey] = Field(default_factory=list, max_length=2)
    empty_policy: Literal["unknown", "zero"] = "unknown"


class RelationExpr(ContractModel):
    kind: Literal["relation"]
    relation_key: StableKey
    quantifier: Literal["exists", "all", "single"]
    expr: Expr


Expr = Annotated[
    LiteralExpr
    | FieldExpr
    | MetricExpr
    | CompareExpr
    | LogicExpr
    | FunctionExpr
    | AggregateExpr
    | RelationExpr,
    Field(discriminator="kind"),
]
for _model in (CompareExpr, LogicExpr, FunctionExpr, AggregateExpr, RelationExpr):
    _model.model_rebuild()
EXPRESSION_ADAPTER: TypeAdapter[Expr] = TypeAdapter(Expr)


def parse_expression(value: JsonValue, *, scope_filter: bool = False) -> Expr:
    """Validate structure only; compiler must resolve types, permissions and dependencies."""
    canonical_json(value)
    stack = [(value, 1)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        if not isinstance(item, dict):
            raise ContractError("EXPRESSION_OBJECT_REQUIRED")
        nodes += 1
        if depth > 8 or nodes > 100:
            raise ContractError("EXPRESSION_COMPLEXITY_LIMIT")
        kind = item.get("kind")
        if kind == "logic" and item.get("args") == []:
            if not (scope_filter and depth == 1 and item.get("op") == "AND"):
                raise ContractError("EMPTY_LOGIC")
        children = []
        if kind in {"logic", "function"} and isinstance(item.get("args"), list):
            children.extend(item["args"])
        if kind == "compare":
            children.extend(item[k] for k in ("left", "right") if item.get(k) is not None)
            if isinstance(item.get("bounds"), list):
                children.extend(item["bounds"])
        if kind == "aggregate":
            children.extend(item[k] for k in ("input", "filter") if item.get(k) is not None)
        if kind == "relation" and "expr" in item:
            children.append(item["expr"])
        stack.extend((child, depth + 1) for child in children)
    return EXPRESSION_ADAPTER.validate_python(value)
