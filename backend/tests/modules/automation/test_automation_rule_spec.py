"""Rule structure fixtures. No source, permission, or channel access."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.modules.automation.rule_spec import RuleSpec, parse_rule, rule_hash


def fixture():
    yes = {"kind": "literal", "type": "boolean", "value": True}
    actions = [
        {
            "key": "owner_message",
            "type": "notify",
            "recipient": {"kind": "dynamic_role", "key": "purchase_owner"},
            "channels": ["feishu"],
            "template": {"key": "overdue", "version": 1},
            "delivery": {"mode": "immediate"},
        },
    ]
    for key, phase in (("supervisor_message", "escalation"), ("recovery_message", "recovery")):
        action = deepcopy(actions[0])
        action["key"] = key
        action["parameters"] = {"phase": phase}
        actions.append(action)
    return {
        "schema_version": 1,
        "root_source": {"key": "test.purchase", "version": 1},
        "scope": {"mode": "dynamic", "max_grant_ref": "fixture-scope", "filter": yes},
        "triggers": [
            {"key": "daily", "type": "schedule", "cron": "0 9 * * *", "timezone": "Asia/Taipei"}
        ],
        "detection_grain": ["scope_key", "object_key"],
        "condition": {
            "kind": "compare",
            "op": "lt",
            "left": {"kind": "field", "id": "received"},
            "right": {"kind": "field", "id": "quantity"},
        },
        "branches": [{"key": "overdue", "priority": 10, "when": yes, "actions": actions}],
        "episode": {
            "mode": "on_enter",
            "repeat": {"interval_hours": 24, "action_keys": ["owner_message"]},
            "escalation": [{"after_hours": 72, "action_key": "supervisor_message"}],
            "recovery": True,
            "recovery_action_keys": ["recovery_message"],
        },
    }


def test_complete_rule_and_default_hash():
    raw = fixture()
    assert parse_rule(raw).branches[0].actions[1].key == "supervisor_message"
    assert rule_hash(raw) == "c8f9b0baf6ebb91a4f22a6f1129b4ca4840e59107ea5a6ee82df8a2a738b73f3"
    explicit = deepcopy(raw)
    explicit["branch_mode"] = "first_match"
    assert rule_hash(raw) == rule_hash(explicit)
    assert RuleSpec.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize(
    "change",
    ["timezone", "reference", "duplicate", "phase", "scope", "recipient", "delivery", "condition"],
)
def test_invalid_rules(change):
    raw = fixture()
    action = raw["branches"][0]["actions"][0]
    if change == "timezone":
        raw["triggers"][0].pop("timezone")
    elif change == "reference":
        raw["episode"]["escalation"][0]["action_key"] = "missing"
    elif change == "duplicate":
        raw["branches"][0]["actions"].append(deepcopy(action))
    elif change == "phase":
        raw["episode"]["escalation"][0]["action_key"] = "owner_message"
    elif change == "scope":
        raw["scope"]["mode"] = "fixed"
    elif change == "recipient":
        action["recipient"] = {"kind": "employee_ids", "department_ids": ["dept"]}
    elif change == "delivery":
        action["delivery"] = {"mode": "aggregate"}
    elif change == "condition":
        raw["condition"] = {"kind": "logic", "op": "AND", "args": []}
    with pytest.raises(ValidationError):
        parse_rule(raw)


def test_event_change_requires_fields():
    raw = fixture()
    raw["triggers"] = [{"key": "changed", "type": "field_changed", "event_key": "test.change"}]
    with pytest.raises(ValidationError, match="CHANGED_FIELDS_REQUIRED"):
        parse_rule(raw)


def test_unknown_extension_is_syntax_only():
    raw = fixture()
    raw["root_source"]["key"] = "hr.employee_contract"
    raw["branches"][0]["actions"][0]["recipient"] = {
        "kind": "hr.manager_resolver",
        "parameters": {"role": "supervisor"},
    }
    assert parse_rule(raw).root_source.key == "hr.employee_contract"


@pytest.mark.parametrize("version", [True, 1.0, "1", 2])
def test_schema_version_must_be_integer_one(version):
    raw = fixture()
    raw["schema_version"] = version
    with pytest.raises(ValueError):
        parse_rule(raw)


def test_nonboolean_condition_rejected():
    raw = fixture()
    raw["condition"] = {"kind": "literal", "type": "integer", "value": 1}
    with pytest.raises(ValidationError, match="BOOLEAN_CONDITION_REQUIRED"):
        parse_rule(raw)


def test_orphan_phase_action_rejected():
    raw = fixture()
    raw["episode"]["escalation"] = []
    with pytest.raises(ValidationError, match="UNREFERENCED_PHASE_ACTION"):
        parse_rule(raw)
