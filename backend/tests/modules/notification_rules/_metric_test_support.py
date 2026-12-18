"""Small builders shared by the notification-rules P1 tests (synthetic only)."""

from __future__ import annotations

from typing import Any

from app.modules.notification_rules.engine import RuleSpec

METRIC_KEY = "pmc_purchase_board.overdue_purchase_order"
PAGE_KEY = "pmc_purchase_board"


def expression(*conditions: tuple[str, str, Any]) -> dict[str, Any]:
    return {
        "logic": "and",
        "groups": [
            {
                "logic": "and",
                "conditions": [
                    {"field": field, "op": op, "value": value} for field, op, value in conditions
                ],
            }
        ],
    }


def metric_rule_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": "采购逾期草稿",
        "event_key": "metric_alert",
        "page_key": PAGE_KEY,
        "metric_key": METRIC_KEY,
        "enabled": False,
        "condition": expression(("overdue_days", "gt", 0)),
        "group_template": "【{event_key}】{message}：{overdue_days}",
        "personal_template": "【{event_key}】{message}",
    }
    data.update(overrides)
    return data


def metric_rule(**overrides: Any) -> RuleSpec:
    return RuleSpec.model_validate(metric_rule_dict(**overrides))


def valid_facts(**overrides: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "stage_code": "S3",
        "overdue_days": 5,
        "store_attributed": True,
    }
    facts.update(overrides)
    return facts
