"""Pure tests for the metric_alert simulator (three-state + hard admission)."""

from __future__ import annotations

import pytest

from app.modules.notification_rules.engine import RuleSpec, simulate
from tests.modules.notification_rules._metric_test_support import (
    expression,
    metric_rule,
    valid_facts,
)


def test_positive_match_and_contract_fields() -> None:
    result = simulate(metric_rule(), [{"object_key": "r1", "facts": valid_facts()}])
    assert result["total"] == 1
    assert result["matches"] == 1
    assert result["unknowns"] == 0
    assert result["no_matches"] == 0
    assert result["delivery_count"] == 0
    row = result["results"][0]
    assert row["result"] == "match"
    assert row["reason"] is None
    assert row["branches"] == []
    assert row["rendered"]["group"] == "【metric_alert】合成模拟：5"
    assert row["rendered"]["personal"] == "【metric_alert】合成模拟"
    assert row["trace"][0]["result"] == "match"
    assert row["trace"][0]["conditions"][0]["field"] == "stage_code"


@pytest.mark.parametrize(
    "fact_overrides",
    [
        {"stage_code": "S9"},
        {"stage_code": "S0"},
        {"stage_code": "UNKNOWN"},
        {"store_attributed": False},
        {"overdue_days": 0},
        {"overdue_days": -1},
    ],
)
def test_hard_admission_known_negative_is_no_match(fact_overrides: dict) -> None:
    result = simulate(metric_rule(), [{"object_key": "r1", "facts": valid_facts(**fact_overrides)}])
    assert result["results"][0]["result"] == "no_match"
    assert result["results"][0]["reason"] == "HARD_ADMISSION_FAILED"
    assert result["matches"] == 0


@pytest.mark.parametrize(
    "facts",
    [
        {"overdue_days": 5, "store_attributed": True},
        {"stage_code": None, "overdue_days": 5, "store_attributed": True},
        {"stage_code": "S3", "overdue_days": None, "store_attributed": True},
        {"stage_code": "S3", "overdue_days": 5, "store_attributed": None},
        {"stage_code": 3, "overdue_days": 5, "store_attributed": True},
        {"stage_code": "S3", "overdue_days": "5", "store_attributed": True},
        {"stage_code": "S3", "overdue_days": True, "store_attributed": True},
        {"stage_code": "S3", "overdue_days": float("nan"), "store_attributed": True},
        {"stage_code": "S3", "overdue_days": 5, "store_attributed": "true"},
    ],
)
def test_hard_admission_missing_or_invalid_type_is_unknown(facts: dict) -> None:
    result = simulate(metric_rule(), [{"object_key": "r1", "facts": facts}])
    assert result["results"][0]["result"] == "unknown"
    assert result["unknowns"] == 1
    assert result["results"][0]["reason"] in {
        "MISSING_HARD_FACT",
        "INVALID_HARD_FACT",
    }


def test_wfs_not_ready_only_required_when_referenced() -> None:
    plain = simulate(metric_rule(), [{"object_key": "r1", "facts": valid_facts()}])
    assert plain["results"][0]["result"] == "match"

    rule = metric_rule(
        condition=expression(("overdue_days", "gt", 0), ("wfs_not_ready", "eq", False))
    )
    missing = simulate(rule, [{"object_key": "r1", "facts": valid_facts()}])
    assert missing["results"][0]["result"] == "unknown"
    assert missing["results"][0]["reason"] == "MISSING_FACT"

    present = simulate(rule, [{"object_key": "r1", "facts": valid_facts(wfs_not_ready=True)}])
    assert present["results"][0]["result"] == "no_match"
    invalid = simulate(rule, [{"object_key": "r1", "facts": valid_facts(wfs_not_ready="no")}])
    assert invalid["results"][0]["result"] == "unknown"


def test_scope_and_branches() -> None:
    rule = metric_rule(
        scope={"store_id": ["s1"]},
        branches=[
            {
                "label": "严重",
                "when": expression(("overdue_days", "gte", 3)),
                "recipients": {},
            }
        ],
    )
    ok = simulate(
        rule,
        [{"object_key": "r1", "facts": valid_facts(store_id="s1")}],
    )
    assert ok["results"][0]["result"] == "match"
    assert ok["results"][0]["branches"] == ["严重"]

    missing = simulate(rule, [{"object_key": "r1", "facts": valid_facts()}])
    assert missing["results"][0]["result"] == "unknown"
    assert missing["results"][0]["reason"] == "MISSING_SCOPE_FACT"

    outside = simulate(rule, [{"object_key": "r1", "facts": valid_facts(store_id="s2")}])
    assert outside["results"][0]["result"] == "no_match"
    assert outside["results"][0]["reason"] == "SCOPE_MISMATCH"


def test_rendered_template_only_uses_catalog_fields() -> None:
    rule = metric_rule(
        group_template="【{event_key}】{message}:{overdue_days}:{sku}:{store_attributed}",
    )
    output = simulate(
        rule,
        [{"object_key": "r1", "facts": valid_facts(sku="SECRET-X")}],
    )
    rendered = output["results"][0]["rendered"]["group"]
    assert rendered == "【metric_alert】合成模拟:5:—:—"
    assert "SECRET-X" not in rendered


def test_legacy_simulate_shape_is_unchanged() -> None:
    old = RuleSpec.model_validate(
        {
            "name": "旧库存草稿",
            "event_key": "inventory_alert",
            "condition": {
                "logic": "and",
                "groups": [
                    {
                        "logic": "and",
                        "conditions": [{"field": "available_stock", "op": "lt", "value": 10}],
                    }
                ],
            },
        }
    )
    output = simulate(old, [{"object_key": "s1", "facts": {"available_stock": 3}}])
    assert output["matches"] == 1
    assert "delivery_count" not in output
    assert "rendered" not in output["results"][0]
    assert "reason" not in output["results"][0]
