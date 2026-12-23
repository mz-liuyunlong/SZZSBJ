"""Pure checks for the P1 read-only notification metric registry."""

from __future__ import annotations

import pytest

from app.modules.notification_rules import metric_registry as registry
from tests.modules.notification_rules._metric_test_support import (
    METRIC_KEY,
    PAGE_KEY,
    metric_rule,
)


def test_single_approved_metric_and_frozen_metadata() -> None:
    registry.validate_registry()
    metrics = registry.approved_metrics()
    assert len(metrics) == 1
    metric = metrics[0]
    assert metric.metric_key == METRIC_KEY
    assert metric.page_key == PAGE_KEY
    assert metric.page_label == "采购看板"
    assert metric.event_key == "metric_alert"
    assert metric.permission_key == "page:pmc:purchase-board:view"
    assert metric.page_permission_key == "page:pmc:purchase-board:view"
    assert metric.unit == "day"
    assert metric.aggregation == "row"
    assert metric.business_timezone == "UTC"
    assert metric.business_date_field is None
    assert metric.freshness_field == "calculated_at"
    assert metric.freshness_max_minutes is None
    assert metric.trigger_cadence == "after_refresh"
    assert metric.state_key_fields == (
        "stage_code",
        "overdue_days",
        "wfs_not_ready",
        "threshold_days",
        "due_date",
        "remaining_quantity",
    )
    assert metric.object_key_fields == (
        "source_account_ref",
        "order_sn",
        "order_item_id",
        "plan_key",
    )
    assert metric.dedup_key == "{metric_key}:{object_key}:{state_seq}:{state_fingerprint}"
    assert metric.scope_fields == {
        "store": "store_id",
        "sku": "sku",
        "owner": "owner_uid",
        "item_id": "item_id",
    }


def test_condition_fields_are_exactly_the_three_whitelisted_fields() -> None:
    metric = registry.get_metric(METRIC_KEY)
    assert metric is not None
    fields = {field.key: field for field in metric.condition_fields}
    assert list(fields) == ["overdue_days", "stage_code", "wfs_not_ready"]
    assert "store_attributed" not in fields
    assert fields["overdue_days"].kind == "number"
    assert fields["overdue_days"].default_op == "gt"
    assert fields["overdue_days"].default_value == 0
    assert fields["stage_code"].kind == "enum"
    assert fields["stage_code"].enum_values == ("S2", "S3", "S4", "S9", "S0", "UNKNOWN")
    assert fields["stage_code"].default_op == "in"
    assert fields["stage_code"].default_value == ("S2", "S3", "S4")
    assert fields["wfs_not_ready"].kind == "bool"
    assert fields["wfs_not_ready"].operators == ("eq",)


def test_unknown_or_unapproved_metric_is_not_returned() -> None:
    assert registry.get_metric("pmc_purchase_board.pending_purchase_plan") is None
    assert registry.get_metric("") is None
    assert registry.metrics_for_page("not-a-page") == ()


def test_public_dict_is_json_safe() -> None:
    import json

    payload = registry.get_metric(METRIC_KEY).as_dict()  # type: ignore[union-attr]
    json.dumps(payload)
    assert payload["condition_fields"][1]["default_value"] == ["S2", "S3", "S4"]
    assert payload["freshness_max_minutes"] is None
    assert payload["business_timezone"] == "UTC"


def test_metric_rule_validation_accepts_the_catalog_rule() -> None:
    metric = registry.validate_metric_rule(metric_rule())
    assert metric.metric_key == METRIC_KEY


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"page_key": "another_page"}, registry.METRIC_PAGE_MISMATCH),
        ({"event_key": "inventory_alert"}, registry.METRIC_EVENT_MISMATCH),
        ({"metric_key": "pmc_purchase_board.pending_purchase_plan"}, registry.METRIC_NOT_APPROVED),
        ({"metric_key": None}, registry.METRIC_NOT_APPROVED),
        (
            {
                "condition": {
                    "logic": "and",
                    "groups": [
                        {
                            "logic": "and",
                            "conditions": [
                                {"field": "store_attributed", "op": "eq", "value": True}
                            ],
                        }
                    ],
                }
            },
            registry.METRIC_FIELD_UNREGISTERED,
        ),
        (
            {
                "condition": {
                    "logic": "and",
                    "groups": [
                        {
                            "logic": "and",
                            "conditions": [
                                {"field": "overdue_days", "op": "contains", "value": "1"}
                            ],
                        }
                    ],
                }
            },
            registry.METRIC_OPERATOR_UNSUPPORTED,
        ),
        ({"scope": {"store": ["s1"]}}, registry.METRIC_FIELD_UNREGISTERED),
    ],
)
def test_metric_rule_validation_error_codes(overrides: dict, code: str) -> None:
    with pytest.raises(registry.MetricRuleError) as exc_info:
        registry.validate_metric_rule(metric_rule(**overrides))
    assert exc_info.value.code == code


def test_metric_rule_validation_accepts_scope_and_branches() -> None:
    rule = metric_rule(
        scope={"store_id": ["s1"], "sku": ["sku1"]},
        branches=[
            {
                "label": "严重",
                "when": {
                    "logic": "and",
                    "groups": [
                        {
                            "logic": "and",
                            "conditions": [{"field": "wfs_not_ready", "op": "eq", "value": True}],
                        }
                    ],
                },
                "recipients": {},
            }
        ],
    )
    assert registry.validate_metric_rule(rule).metric_key == METRIC_KEY
