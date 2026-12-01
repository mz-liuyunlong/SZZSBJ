"""Synthetic rule cost accounting; chosen limits are test inputs, not policy."""

import pytest

from app.modules.automation.catalog import build_catalog_snapshot
from app.modules.automation.computation_registry import build_computation_registry
from app.modules.automation.contracts import ContractError, ExtensionDescriptor
from app.modules.automation.manifest import SourceManifest
from app.modules.automation.rule_spec import parse_rule
from app.modules.automation.static_budget import (
    ApprovedCostCaps,
    enforce_static_cost,
    estimate_static_rule_cost,
)


def _source():
    def field(name, type_):
        return {
            "field_id": name,
            "label": "Synthetic",
            "dictionary_ref": "fixture-dictionary",
            "type": type_,
            "nullable": False,
            "lineage_ref": "fixture-lineage",
            "owner_ref": "fixture-owner",
            "sensitivity": "internal",
            "field_permission": "fixture-read",
            **({"timezone": "UTC"} if type_ == "timestamp" else {}),
        }

    return SourceManifest.model_validate(
        {
            "schema_version": 1,
            "source_key": "synthetic.cost",
            "version": 1,
            "lifecycle": "approved",
            "contract_ref": "fixture-contract",
            "authority_ref": "fixture-authority",
            "owner_ref": "fixture-owner",
            "provider_kind": "approved_read_model",
            "adapter_key": "fixture.cost",
            "capabilities": ["get_by_keys"],
            "grain": "item",
            "identity": ["item_id"],
            "scope_fields": ["tenant_id"],
            "source_revision": "revision",
            "as_of": "as_of",
            "fields": [
                field("item_id", "id"),
                field("tenant_id", "id"),
                field("revision", "id"),
                field("as_of", "timestamp"),
            ],
            "freshness": {"max_age_seconds": 3600, "timezone": "UTC"},
            "approval_ref": "fixture-approval",
        }
    )


def _descriptor(kind, key, input_contract, output_contract):
    return ExtensionDescriptor.model_validate(
        {
            "kind": kind,
            "key": key,
            "version": 1,
            "schema_version": 1,
            "owner_ref": "fixture-owner",
            "approval_ref": "fixture-approval",
            "config_schema": {},
            "input_contract": input_contract,
            "output_contract": output_contract,
            "compatibility": "compatible",
            "implementation_ref": f"fixture.{kind}",
            "lifecycle": "approved",
        }
    )


def _computations(descriptors=()):
    snapshot = build_catalog_snapshot(
        descriptors,
        [_source()],
        implementation_allowlist={
            "metric": frozenset({"fixture.metric"}),
            "function": frozenset({"fixture.function"}),
        },
        adapter_allowlist=frozenset({"fixture.cost"}),
        verify_approval=lambda _entry: True,  # Synthetic test double only.
    )
    return build_computation_registry(snapshot)


def _rule(condition):
    yes = {"kind": "literal", "type": "boolean", "value": True}
    return parse_rule(
        {
            "schema_version": 1,
            "root_source": {"key": "synthetic.cost", "version": 1},
            "scope": {"mode": "dynamic", "max_grant_ref": "fixture-grant", "filter": yes},
            "triggers": [
                {"key": "daily", "type": "schedule", "cron": "0 9 * * *", "timezone": "UTC"}
            ],
            "detection_grain": ["item_id"],
            "condition": condition,
            "branches": [
                {
                    "key": "alert",
                    "priority": 1,
                    "when": yes,
                    "actions": [
                        {
                            "key": "message",
                            "type": "notify",
                            "recipient": {
                                "kind": "employee_ids",
                                "employee_ids": ["fixture-employee"],
                            },
                            "channels": ["fixture-channel"],
                            "template": {"key": "fixture-template", "version": 1},
                            "delivery": {"mode": "immediate"},
                        }
                    ],
                }
            ],
        }
    )


def test_caps_are_mandatory_and_not_invented_by_estimator():
    cost = estimate_static_rule_cost(
        _rule({"kind": "literal", "type": "boolean", "value": True}), _computations()
    )
    assert (cost.expression_nodes, cost.function_cost, cost.metric_expansions) == (3, 0, 0)
    with pytest.raises(ContractError, match="COST_CAP_APPROVAL_REQUIRED"):
        enforce_static_cost(cost, caps=None, verify_approval=None)
    caps = ApprovedCostCaps(3, 1, 1, "fixture-approval")
    with pytest.raises(ContractError, match="COST_CAP_APPROVAL_REQUIRED"):
        enforce_static_cost(cost, caps=caps, verify_approval=None)
    with pytest.raises(ContractError, match="COST_CAP_NOT_APPROVED"):
        enforce_static_cost(cost, caps=caps, verify_approval=lambda _caps: False)
    enforce_static_cost(cost, caps=caps, verify_approval=lambda _caps: True)
    with pytest.raises(ContractError, match="RULE_STATIC_COST_LIMIT"):
        enforce_static_cost(
            cost,
            caps=ApprovedCostCaps(2, 1, 1, "fixture-approval"),
            verify_approval=lambda _caps: True,
        )


def test_transitive_metric_function_cost_is_counted():
    call = {
        "kind": "function",
        "name": "synthetic.identity",
        "version": 1,
        "args": [{"kind": "literal", "type": "decimal", "value": "1.0000"}],
    }
    function = _descriptor(
        "function",
        "synthetic.identity",
        {"args": [{"type": "decimal"}], "deterministic": True, "max_cost": 7},
        {"type": "decimal"},
    )
    metric = _descriptor(
        "metric",
        "synthetic.score",
        {
            "root_source": {"key": "synthetic.cost", "version": 1},
            "grain": ["item_id"],
            "expression": call,
        },
        {"type": "decimal"},
    )
    condition = {
        "kind": "compare",
        "op": "gt",
        "left": {"kind": "metric", "key": "synthetic.score", "version": 1},
        "right": {"kind": "literal", "type": "decimal", "value": "0.0000"},
    }
    cost = estimate_static_rule_cost(_rule(condition), _computations([function, metric]))
    assert (cost.expression_nodes, cost.function_cost, cost.metric_expansions) == (7, 7, 1)
    with pytest.raises(ContractError, match="RULE_STATIC_COST_LIMIT"):
        enforce_static_cost(
            cost,
            caps=ApprovedCostCaps(7, 6, 1, "fixture-approval"),
            verify_approval=lambda _caps: True,
        )


def test_unregistered_metric_and_invalid_caps_fail_closed():
    condition = {
        "kind": "compare",
        "op": "gt",
        "left": {"kind": "metric", "key": "synthetic.missing", "version": 1},
        "right": {"kind": "literal", "type": "decimal", "value": "0.0000"},
    }
    with pytest.raises(ContractError, match="CAPABILITY_NOT_READY"):
        estimate_static_rule_cost(_rule(condition), _computations())
    with pytest.raises(ContractError, match="INVALID_COST_CAP"):
        ApprovedCostCaps(0, 1, 1, "fixture-approval")
