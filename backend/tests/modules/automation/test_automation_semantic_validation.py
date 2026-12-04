"""Synthetic-only semantic checks; no business provider or IAM grant is created."""

import pytest

from app.modules.automation.catalog import build_catalog_snapshot
from app.modules.automation.computation_registry import build_computation_registry
from app.modules.automation.contracts import ContractError, ExtensionDescriptor
from app.modules.automation.expressions import VersionedRef, parse_expression
from app.modules.automation.manifest import SourceManifest
from app.modules.automation.rule_spec import parse_rule
from app.modules.automation.semantic_validation import (
    validate_expression_semantics,
    validate_rule_field_semantics,
)


def _source():
    def field(field_id, type_, *, currency=None, nullable=False, permission="read"):
        item = {
            "field_id": field_id,
            "label": "Synthetic",
            "dictionary_ref": "fixture-dictionary",
            "type": type_,
            "nullable": nullable,
            "lineage_ref": "fixture-lineage",
            "owner_ref": "fixture-owner",
            "sensitivity": "internal",
            "field_permission": permission,
        }
        if currency:
            item["currency"] = currency
        if type_ == "timestamp":
            item["timezone"] = "UTC"
        return item

    return SourceManifest.model_validate(
        {
            "schema_version": 1,
            "source_key": "synthetic.sales",
            "version": 1,
            "lifecycle": "approved",
            "contract_ref": "fixture-contract",
            "authority_ref": "fixture-authority",
            "owner_ref": "fixture-owner",
            "provider_kind": "approved_read_model",
            "adapter_key": "fixture.sales",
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
                field("profit", "money", currency="USD"),
                field("private_profit", "money", currency="USD", permission="restricted"),
            ],
            "freshness": {"max_age_seconds": 3600, "timezone": "UTC"},
            "approval_ref": "fixture-approval",
        }
    )


def _metric(expression):
    return ExtensionDescriptor.model_validate(
        {
            "kind": "metric",
            "key": "synthetic.total",
            "version": 1,
            "schema_version": 1,
            "owner_ref": "fixture-owner",
            "approval_ref": "fixture-approval",
            "config_schema": {},
            "input_contract": {
                "root_source": {"key": "synthetic.sales", "version": 1},
                "grain": ["item_id"],
                "expression": expression,
            },
            "output_contract": {"type": "money", "currency": "USD"},
            "compatibility": "compatible",
            "implementation_ref": "fixture.metric",
            "lifecycle": "approved",
        }
    )


def _validate(expression, *, descriptors=(), grant=None, boolean=False):
    catalog = build_catalog_snapshot(
        descriptors,
        [_source()],
        implementation_allowlist={"metric": frozenset({"fixture.metric"})},
        adapter_allowlist=frozenset({"fixture.sales"}),
        verify_approval=lambda _entry: True,  # Synthetic admission only.
    )
    return validate_expression_semantics(
        parse_expression(expression),
        source_ref=VersionedRef(key="synthetic.sales", version=1),
        catalog=catalog,
        computations=build_computation_registry(catalog),
        verify_field_permission=grant,
        require_boolean=boolean,
    )


def _field(name):
    return {"kind": "field", "id": name}


def _money(value, currency="USD"):
    return {"kind": "literal", "type": "money", "value": value, "currency": currency}


def test_authorized_money_comparison_is_boolean():
    result = _validate(
        {"kind": "compare", "op": "gt", "left": _field("profit"), "right": _money("1.0000")},
        grant=lambda _source, permission: permission == "read",
        boolean=True,
    )
    assert result.type == "boolean"


def test_approved_id_list_and_timestamp_order_have_boolean_contracts():
    def grant(_source, permission):
        return permission == "read"

    member = {
        "kind": "compare",
        "op": "in",
        "left": _field("item_id"),
        "right": {"kind": "literal", "type": "list", "value": ["synthetic-a", "synthetic-b"]},
    }
    assert _validate(member, grant=grant, boolean=True).type == "boolean"
    before = {
        "kind": "compare",
        "op": "before",
        "left": _field("as_of"),
        "right": {"kind": "literal", "type": "timestamp", "value": "2026-01-15T00:00:00+00:00"},
    }
    assert _validate(before, grant=grant, boolean=True).type == "boolean"
    with pytest.raises(ContractError, match="COMPARISON_TYPE_MISMATCH"):
        _validate({**member, "left": _field("profit")}, grant=grant, boolean=True)


@pytest.mark.parametrize(
    ("expression", "error"),
    [
        (_field("profit"), "FIELD_PERMISSION_VERIFIER_REQUIRED"),
        (_field("unknown"), "FIELD_NOT_IN_SOURCE"),
        (_field("private_profit"), "FIELD_NOT_ALLOWED"),
        (
            {"kind": "compare", "op": "gt", "left": _field("profit"), "right": _money("1", "EUR")},
            "COMPARISON_TYPE_MISMATCH",
        ),
        (
            {"kind": "logic", "op": "AND", "args": [_field("profit")]},
            "BOOLEAN_OPERAND_REQUIRED",
        ),
        (
            {
                "kind": "aggregate",
                "op": "sum",
                "input": _field("profit"),
                "grain": ["item_id"],
                "distinct_keys": ["item_id"],
            },
            "RELATION_OR_AGGREGATE_NOT_READY",
        ),
    ],
)
def test_unknown_or_unauthorized_semantics_fail_closed(expression, error):
    with pytest.raises(ContractError, match=error):
        _validate(
            expression,
            grant=None
            if error == "FIELD_PERMISSION_VERIFIER_REQUIRED"
            else lambda _s, p: p == "read",
        )


def test_metric_cannot_hide_restricted_field_from_permission_check():
    ref = {"kind": "metric", "key": "synthetic.total", "version": 1}
    with pytest.raises(ContractError, match="FIELD_NOT_ALLOWED"):
        _validate(
            ref,
            descriptors=[_metric(_field("private_profit"))],
            grant=lambda _s, p: p == "read",
        )


def test_metric_permitted_field_retains_declared_money_type():
    result = _validate(
        {"kind": "metric", "key": "synthetic.total", "version": 1},
        descriptors=[_metric(_field("profit"))],
        grant=lambda _s, p: p == "read",
    )
    assert result.type == "money"
    assert result.currency == "USD"


def test_permission_verifier_exception_is_safe_error():
    def fail(_source, _permission):
        raise RuntimeError("sensitive failure detail")

    with pytest.raises(ContractError, match="FIELD_PERMISSION_CHECK_FAILED"):
        _validate(_field("profit"), grant=fail)


def _rule():
    return {
        "schema_version": 1,
        "root_source": {"key": "synthetic.sales", "version": 1},
        "scope": {
            "mode": "dynamic",
            "max_grant_ref": "fixture-scope",
            "filter": {"kind": "literal", "type": "boolean", "value": True},
        },
        "triggers": [{"key": "daily", "type": "schedule", "cron": "0 9 * * *", "timezone": "UTC"}],
        "detection_grain": ["item_id"],
        "condition": {
            "kind": "compare",
            "op": "gt",
            "left": _field("profit"),
            "right": _money("1.0000"),
        },
        "branches": [
            {
                "key": "alert",
                "priority": 1,
                "when": {"kind": "literal", "type": "boolean", "value": True},
                "actions": [
                    {
                        "key": "message",
                        "type": "notify",
                        "recipient": {"kind": "employee_ids", "employee_ids": ["fixture-employee"]},
                        "channels": ["fixture-channel"],
                        "template": {"key": "fixture-template", "version": 1},
                        "delivery": {"mode": "immediate"},
                    }
                ],
            }
        ],
    }


def _validate_rule(raw):
    catalog = build_catalog_snapshot(
        [],
        [_source()],
        implementation_allowlist={},
        adapter_allowlist=frozenset({"fixture.sales"}),
        verify_approval=lambda _entry: True,
    )
    return validate_rule_field_semantics(
        parse_rule(raw),
        catalog=catalog,
        computations=build_computation_registry(catalog),
        verify_field_permission=lambda _s, p: p == "read",
    )


def test_rule_checks_all_conditions_and_detection_grain():
    raw = _rule()
    assert _validate_rule(raw) is None
    raw["branches"][0]["when"] = {
        "kind": "compare",
        "op": "gt",
        "left": _field("private_profit"),
        "right": _money("1.0000"),
    }
    with pytest.raises(ContractError, match="FIELD_NOT_ALLOWED"):
        _validate_rule(raw)


def test_rule_rejects_unknown_detection_grain():
    raw = _rule()
    raw["detection_grain"] = ["missing_id"]
    with pytest.raises(ContractError, match="DETECTION_GRAIN_NOT_IN_SOURCE"):
        _validate_rule(raw)
