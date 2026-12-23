"""P1 read-only notification metric catalog.

Only the purchase-board overdue row metric is approved.  This module is the single
source of truth for the catalog API and for metric rule validation.  It contains no
database access, no network access and no runtime event producer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

MetricKind = Literal["number", "enum", "bool", "text"]

READY_FOR_PRP = "READY_FOR_PRP"
DECISION_REF = "docs/data-sources/decisions/notification-metrics-catalog-decision.md"

# Error codes frozen by PRP / design §2.5 for metric rule validation (HTTP 422).
METRIC_NOT_APPROVED = "NOTIFICATION_METRIC_NOT_APPROVED"
METRIC_PAGE_MISMATCH = "NOTIFICATION_METRIC_PAGE_MISMATCH"
METRIC_EVENT_MISMATCH = "NOTIFICATION_METRIC_EVENT_MISMATCH"
METRIC_FIELD_UNREGISTERED = "NOTIFICATION_METRIC_FIELD_UNREGISTERED"
METRIC_OPERATOR_UNSUPPORTED = "NOTIFICATION_METRIC_OPERATOR_UNSUPPORTED"

# Hard admission facts are always required for a metric sample; store_attributed is
# never a user condition field.  stage_code / overdue_days are also condition fields.
REQUIRED_HARD_FACTS: tuple[str, ...] = ("stage_code", "overdue_days", "store_attributed")
ELIGIBLE_STAGES: tuple[str, ...] = ("S2", "S3", "S4")
KNOWN_NON_ELIGIBLE_STAGES: tuple[str, ...] = ("S0", "S9", "UNKNOWN")


class MetricRuleError(ValueError):
    """A metric-rule constraint violation that maps to a frozen API error code."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(code if not detail else f"{code}: {detail}")


@dataclass(frozen=True, slots=True)
class MetricConditionField:
    key: str
    label: str
    kind: MetricKind
    operators: tuple[str, ...]
    unit: str | None = None
    enum_values: tuple[str, ...] | None = None
    default_op: str | None = None
    default_value: Any = None

    def as_dict(self) -> dict[str, Any]:
        default_value = (
            list(self.default_value)
            if isinstance(self.default_value, tuple)
            else self.default_value
        )
        return {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "operators": list(self.operators),
            "unit": self.unit,
            "enum_values": list(self.enum_values) if self.enum_values is not None else None,
            "default_op": self.default_op,
            "default_value": default_value,
        }


@dataclass(frozen=True, slots=True)
class MetricDefinition:
    page_key: str
    page_label: str
    page_permission_key: str
    metric_key: str
    event_key: str
    label: str
    description: str
    unit: str
    aggregation: str
    business_timezone: str
    business_date_field: str | None
    freshness_field: str
    freshness_max_minutes: int | None
    trigger_cadence: str
    state_key_fields: tuple[str, ...]
    object_key_fields: tuple[str, ...]
    dedup_key: str
    permission_key: str
    scope_fields: dict[str, str]
    condition_fields: tuple[MetricConditionField, ...]
    status: str
    decision_ref: str
    authority_table: str
    authority_fields: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "page_key": self.page_key,
            "page_label": self.page_label,
            "page_permission_key": self.page_permission_key,
            "metric_key": self.metric_key,
            "event_key": self.event_key,
            "label": self.label,
            "description": self.description,
            "unit": self.unit,
            "aggregation": self.aggregation,
            "business_timezone": self.business_timezone,
            "business_date_field": self.business_date_field,
            "freshness_field": self.freshness_field,
            "freshness_max_minutes": self.freshness_max_minutes,
            "trigger_cadence": self.trigger_cadence,
            "state_key_fields": list(self.state_key_fields),
            "object_key_fields": list(self.object_key_fields),
            "dedup_key": self.dedup_key,
            "permission_key": self.permission_key,
            "scope_fields": dict(self.scope_fields),
            "condition_fields": [field.as_dict() for field in self.condition_fields],
            "status": self.status,
            "decision_ref": self.decision_ref,
            "authority_table": self.authority_table,
            "authority_fields": list(self.authority_fields),
        }


_OVERDUE_CONDITION_FIELDS: tuple[MetricConditionField, ...] = (
    MetricConditionField(
        key="overdue_days",
        label="逾期天数",
        kind="number",
        operators=("gt", "gte", "lt", "lte", "eq", "ne", "between"),
        unit="day",
        default_op="gt",
        default_value=0,
    ),
    MetricConditionField(
        key="stage_code",
        label="采购单阶段",
        kind="enum",
        operators=("eq", "in", "not_in"),
        enum_values=("S2", "S3", "S4", "S9", "S0", "UNKNOWN"),
        default_op="in",
        default_value=("S2", "S3", "S4"),
    ),
    MetricConditionField(
        key="wfs_not_ready",
        label="WFS 未就绪",
        kind="bool",
        operators=("eq",),
    ),
)

_OVERDUE = MetricDefinition(
    page_key="pmc_purchase_board",
    page_label="采购看板",
    page_permission_key="page:pmc:purchase-board:view",
    metric_key="pmc_purchase_board.overdue_purchase_order",
    event_key="metric_alert",
    label="采购看板采购单行逾期天数（待下单/待到货）",
    description=(
        "DWS 刷新时计算的采购单行逾期天数快照；仅采购单阶段 S2 待下单/S3 已下单未到货/S4 "
        "部分到货，须已归属店铺且逾期天数大于 0。不按读取日重算。"
    ),
    unit="day",
    aggregation="row",
    business_timezone="UTC",
    business_date_field=None,
    freshness_field="calculated_at",
    freshness_max_minutes=None,
    trigger_cadence="after_refresh",
    state_key_fields=(
        "stage_code",
        "overdue_days",
        "wfs_not_ready",
        "threshold_days",
        "due_date",
        "remaining_quantity",
    ),
    object_key_fields=("source_account_ref", "order_sn", "order_item_id", "plan_key"),
    dedup_key="{metric_key}:{object_key}:{state_seq}:{state_fingerprint}",
    permission_key="page:pmc:purchase-board:view",
    scope_fields={"store": "store_id", "sku": "sku", "owner": "owner_uid", "item_id": "item_id"},
    condition_fields=_OVERDUE_CONDITION_FIELDS,
    status=READY_FOR_PRP,
    decision_ref=DECISION_REF,
    authority_table="dws_purchase_board",
    authority_fields=(
        "overdue_days",
        "stage_code",
        "wfs_not_ready",
        "store_attributed",
        "threshold_days",
        "due_date",
        "remaining_quantity",
        "store_id",
        "sku",
        "owner_uid",
        "item_id",
        "order_sn",
        "order_item_id",
        "plan_key",
    ),
)

_APPROVED_METRICS: tuple[MetricDefinition, ...] = (_OVERDUE,)


def approved_metrics() -> tuple[MetricDefinition, ...]:
    """Return only READY_FOR_PRP entries; tests may monkeypatch this for empty catalogs."""
    return tuple(metric for metric in _APPROVED_METRICS if metric.status == READY_FOR_PRP)


def get_metric(metric_key: str) -> MetricDefinition | None:
    for metric in approved_metrics():
        if metric.metric_key == metric_key:
            return metric
    return None


def metrics_for_page(page_key: str) -> tuple[MetricDefinition, ...]:
    return tuple(metric for metric in approved_metrics() if metric.page_key == page_key)


def condition_field_map(metric: MetricDefinition) -> dict[str, MetricConditionField]:
    return {field.key: field for field in metric.condition_fields}


def validate_registry() -> None:
    """Startup/test-time self checks for the code registry."""

    metrics = approved_metrics()
    assert len(metrics) == 1, "P1 registry must contain exactly one approved metric"
    assert len({metric.metric_key for metric in metrics}) == 1
    for metric in metrics:
        assert metric.status == READY_FOR_PRP
        assert metric.event_key == "metric_alert"
        assert metric.permission_key == metric.page_permission_key
        assert metric.permission_key == "page:pmc:purchase-board:view"
        assert metric.freshness_max_minutes is None
        assert metric.business_timezone == "UTC"
        assert metric.business_date_field is None
        assert set(metric.scope_fields) == {"store", "sku", "owner", "item_id"}
        assert set(metric.scope_fields.values()) == {
            "store_id",
            "sku",
            "owner_uid",
            "item_id",
        }
        field_keys = [field.key for field in metric.condition_fields]
        assert len(field_keys) == len(set(field_keys))
        assert set(field_keys) == {"overdue_days", "stage_code", "wfs_not_ready"}
        assert "store_attributed" not in field_keys
        for field in metric.condition_fields:
            assert field.default_op is None or field.default_op in field.operators
            if field.default_value is not None:
                assert field.default_op is not None
            if field.kind == "number":
                assert field.unit is not None
            if field.kind == "enum":
                assert field.enum_values
        assert set(metric.state_key_fields) >= set(field_keys)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float, Decimal)):
        return False
    try:
        return Decimal(str(value)).is_finite()
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return False


def _validate_condition_field(fields: dict[str, MetricConditionField], condition: Any) -> None:
    field = fields.get(condition.field)
    if field is None:
        raise MetricRuleError(METRIC_FIELD_UNREGISTERED, str(condition.field))
    if condition.op not in field.operators:
        raise MetricRuleError(METRIC_OPERATOR_UNSUPPORTED, f"{condition.field}:{condition.op}")
    value = condition.value
    if field.kind == "number":
        values = value if condition.op == "between" else [value]
        if not isinstance(values, list) or (condition.op == "between" and len(values) != 2):
            raise MetricRuleError(
                METRIC_OPERATOR_UNSUPPORTED, f"invalid number value: {condition.field}"
            )
        if not all(_is_finite_number(item) for item in values):
            raise MetricRuleError(
                METRIC_OPERATOR_UNSUPPORTED, f"invalid number value: {condition.field}"
            )
    elif field.kind == "bool":
        if not isinstance(value, bool):
            raise MetricRuleError(
                METRIC_OPERATOR_UNSUPPORTED, f"invalid bool value: {condition.field}"
            )
    elif field.kind == "enum":
        enum_values = set(field.enum_values or ())
        if condition.op in ("in", "not_in"):
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise MetricRuleError(
                    METRIC_OPERATOR_UNSUPPORTED, f"invalid enum list: {condition.field}"
                )
            if not all(item in enum_values for item in value):
                raise MetricRuleError(
                    METRIC_OPERATOR_UNSUPPORTED, f"invalid enum value: {condition.field}"
                )
        elif not isinstance(value, str):
            raise MetricRuleError(
                METRIC_OPERATOR_UNSUPPORTED, f"invalid enum value: {condition.field}"
            )
        elif value not in enum_values:
            raise MetricRuleError(
                METRIC_OPERATOR_UNSUPPORTED, f"invalid enum value: {condition.field}"
            )


def validate_metric_rule(rule: Any) -> MetricDefinition:
    """Validate a metric_alert RuleSpec against the approved registry.

    The caller converts MetricRuleError.code into the unified error.code (HTTP 422).
    """

    if getattr(rule, "event_key", None) != "metric_alert":
        raise MetricRuleError(METRIC_EVENT_MISMATCH)
    metric_key = getattr(rule, "metric_key", None)
    if not metric_key:
        raise MetricRuleError(METRIC_NOT_APPROVED)
    metric = get_metric(metric_key)
    if metric is None:
        raise MetricRuleError(METRIC_NOT_APPROVED, metric_key)
    if getattr(rule, "page_key", None) != metric.page_key:
        raise MetricRuleError(METRIC_PAGE_MISMATCH)
    if rule.event_key != metric.event_key:
        raise MetricRuleError(METRIC_EVENT_MISMATCH)

    fields = condition_field_map(metric)
    expressions = [rule.condition]
    if rule.recovery_condition is not None:
        expressions.append(rule.recovery_condition)
    expressions.extend(branch.when for branch in rule.branches)
    for expression in expressions:
        for group in expression.groups:
            for condition in group.conditions:
                _validate_condition_field(fields, condition)
    allowed_scope = set(metric.scope_fields.values())
    for key in rule.scope:
        if key not in allowed_scope:
            raise MetricRuleError(METRIC_FIELD_UNREGISTERED, f"scope:{key}")
    return metric


def is_metric_rule(rule: Any) -> bool:
    """Whether the rule participates in the metric_alert flow (new rule shape)."""

    def field(name: str) -> Any:
        if isinstance(rule, Mapping):
            return rule.get(name)
        return getattr(rule, name, None)

    return (
        field("metric_key") is not None
        or field("page_key") is not None
        or field("event_key") == "metric_alert"
    )
