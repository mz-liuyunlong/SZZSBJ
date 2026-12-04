"""Explicit dependency version fixtures; no actual registry approvals."""

import pytest
from pydantic import ValidationError

from app.modules.automation.contracts import ContractError
from app.modules.automation.dependency_lock import (
    DependencyRef,
    ResolvedDependency,
    collect_dependencies,
    lock_dependencies,
    lock_dependency_closure,
)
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
    raw["extension_refs"].append({"kind": "source", "key": "hr.employee_contract", "version": 1})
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


def test_relation_paths_require_explicit_pins():
    raw = rule_fixture()
    raw["condition"] = {
        "kind": "relation",
        "relation_key": "manager_reviews",
        "quantifier": "exists",
        "expr": {
            "kind": "field",
            "id": "status",
            "relation_path": ["review_owner"],
        },
    }
    with pytest.raises(ContractError, match="UNPINNED_DEPENDENCY:relation"):
        collect_dependencies(parse_rule(raw))
    raw["extension_refs"].extend(
        [
            {"kind": "relation", "key": "manager_reviews", "version": 1},
            {"kind": "relation", "key": "review_owner", "version": 2},
        ]
    )
    refs = {(ref.kind, ref.key, ref.version) for ref in collect_dependencies(parse_rule(raw))}
    assert ("relation", "manager_reviews", 1) in refs
    assert ("relation", "review_owner", 2) in refs


def test_transitive_lock_requires_complete_consistent_acyclic_registry_snapshot():
    rule = parse_rule(rule_fixture())
    direct = collect_dependencies(rule)
    snapshot = {
        (ref.kind, ref.key, ref.version): ResolvedDependency(content_hash="a" * 64)
        for ref in direct
    }
    source_key = ("source", "hr.employee_contract", 2)
    metric = DependencyRef(kind="metric", key="performance.score", version=3)
    function = DependencyRef(kind="function", key="score_ratio", version=1)
    snapshot[source_key] = ResolvedDependency(content_hash="a" * 64, requires=(metric,))
    with pytest.raises(ContractError, match="UNRESOLVED_DEPENDENCY:metric"):
        lock_dependency_closure(rule, snapshot)
    snapshot[(metric.kind, metric.key, metric.version)] = ResolvedDependency(
        content_hash="b" * 64, requires=(function,)
    )
    snapshot[(function.kind, function.key, function.version)] = ResolvedDependency(
        content_hash="c" * 64
    )
    locked = lock_dependency_closure(rule, snapshot)
    assert [(ref.kind, ref.key, ref.version) for ref in locked] == sorted(snapshot)
    assert locked == lock_dependency_closure(rule, dict(reversed(list(snapshot.items()))))

    other_version = DependencyRef(kind="metric", key="performance.score", version=4)
    snapshot[(function.kind, function.key, function.version)] = ResolvedDependency(
        content_hash="c" * 64, requires=(other_version,)
    )
    with pytest.raises(ContractError, match="CONFLICTING_DEPENDENCY_VERSION"):
        lock_dependency_closure(rule, snapshot)

    snapshot[(function.kind, function.key, function.version)] = ResolvedDependency(
        content_hash="c" * 64, requires=(metric,)
    )
    with pytest.raises(ContractError, match="CYCLIC_DEPENDENCY"):
        lock_dependency_closure(rule, snapshot)


def test_transitive_lock_rejects_unbounded_dependency_depth():
    rule = parse_rule(rule_fixture())
    snapshot = {
        (ref.kind, ref.key, ref.version): ResolvedDependency(content_hash="a" * 64)
        for ref in collect_dependencies(rule)
    }
    current = ("source", "hr.employee_contract", 2)
    for index in range(20):
        next_ref = DependencyRef(kind="metric", key=f"synthetic.depth_{index}", version=1)
        snapshot[current] = ResolvedDependency(content_hash="a" * 64, requires=(next_ref,))
        current = (next_ref.kind, next_ref.key, next_ref.version)
    snapshot[current] = ResolvedDependency(content_hash="a" * 64)
    with pytest.raises(ContractError, match="DEPENDENCY_COMPLEXITY_LIMIT"):
        lock_dependency_closure(rule, snapshot)
