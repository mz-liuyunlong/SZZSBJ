"""Explicit dependency version fixtures; no actual registry approvals."""

import pytest
from pydantic import ValidationError

from app.modules.automation.contracts import ContractError
from app.modules.automation.dependency_lock import collect_dependencies, lock_dependencies
from app.modules.automation.rule_spec import parse_rule


def rule_fixture():
    yes = {"kind": "literal", "type": "boolean", "value": True}
    return {
        "schema_version": 1,
        "root_source": {"key": "hr.employee_contract", "version": 2},
        "scope": {"mode": "dynamic", "max_grant_ref": "fixture", "filter": yes},
        "triggers": [{"key": "manual", "type": "manual_preview"}],
        "detection_grain": ["employee_id"],
        "condition": yes,
        "branches": [
            {
                "key": "first",
                "priority": 1,
                "when": yes,
                "actions": [
                    {
                        "key": "notify_owner",
                        "type": "notify",
                        "recipient": {
                            "kind": "supervisor_of",
                            "base": {"kind": "dynamic_role", "key": "owner"},
                        },
                        "channels": ["feishu"],
                        "template": {"key": "contract_due", "version": 3},
                        "delivery": {"mode": "immediate"},
                    }
                ],
            }
        ],
        "extension_refs": [
            {"kind": kind, "key": key, "version": 1}
            for kind, key in (
                ("trigger", "manual_preview"),
                ("action", "notify"),
                ("channel", "feishu"),
                ("recipient_resolver", "supervisor_of"),
                ("recipient_resolver", "dynamic_role"),
            )
        ],
    }


def test_exact_lock_and_sorted_identity():
    raw = rule_fixture()
    refs = collect_dependencies(parse_rule(raw))
    ids = [(ref.kind, ref.key, ref.version) for ref in refs]
    assert len(ids) == 7
    assert ids == sorted(ids)
    assert ("source", "hr.employee_contract", 2) in ids
    assert ("template", "contract_due", 3) in ids
    resolved = dict.fromkeys(ids, "a" * 64)
    locked = lock_dependencies(parse_rule(raw), resolved)
    raw["extension_refs"].reverse()
    assert lock_dependencies(parse_rule(raw), resolved) == locked


def test_missing_pin_and_conflicting_version():
    raw = rule_fixture()
    raw["extension_refs"].pop()
    with pytest.raises(ContractError, match="UNPINNED_DEPENDENCY:recipient_resolver:dynamic_role"):
        collect_dependencies(parse_rule(raw))
    raw = rule_fixture()
    raw["extension_refs"].append(
        {"kind": "source", "key": "hr.employee_contract", "version": 1}
    )
    with pytest.raises(ContractError, match="CONFLICTING_DEPENDENCY_VERSION"):
        collect_dependencies(parse_rule(raw))


def test_missing_and_invalid_hash_are_rejected():
    rule = parse_rule(rule_fixture())
    with pytest.raises(ContractError, match="UNRESOLVED_DEPENDENCY"):
        lock_dependencies(rule, {})
    resolved = {
        (ref.kind, ref.key, ref.version): "not-a-hash" for ref in collect_dependencies(rule)
    }
    with pytest.raises(ValidationError):
        lock_dependencies(rule, resolved)


def test_nested_function_and_cross_source_refs_are_collected():
    raw = rule_fixture()
    raw["condition"] = {
        "kind": "compare",
        "op": "gt",
        "left": {
            "kind": "function",
            "name": "elapsed_days",
            "version": 4,
            "args": [
                {
                    "kind": "field",
                    "id": "due_at",
                    "source_ref": {"key": "performance.review", "version": 1},
                }
            ],
        },
        "right": {"kind": "literal", "type": "integer", "value": 3},
    }
    refs = {(ref.kind, ref.key, ref.version) for ref in collect_dependencies(parse_rule(raw))}
    assert ("function", "elapsed_days", 4) in refs
    assert ("source", "performance.review", 1) in refs
