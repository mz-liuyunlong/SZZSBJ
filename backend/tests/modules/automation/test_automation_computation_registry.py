"""Synthetic typed-registry checks; no real approval or source is involved."""

from copy import deepcopy

import pytest

from app.modules.automation.catalog import build_catalog_snapshot
from app.modules.automation.computation_registry import build_computation_registry
from app.modules.automation.contracts import ContractError, ExtensionDescriptor
from app.modules.automation.manifest import SourceManifest


def _source(*, events=None) -> SourceManifest:
    common = {
        "label": "Synthetic identifier",
        "dictionary_ref": "fixture-dictionary",
        "type": "id",
        "nullable": False,
        "lineage_ref": "fixture-lineage",
        "owner_ref": "fixture-owner",
        "sensitivity": "internal",
        "field_permission": "fixture-read",
    }
    return SourceManifest.model_validate(
        {
            "schema_version": 1,
            "source_key": "synthetic.hr",
            "version": 1,
            "lifecycle": "approved",
            "contract_ref": "fixture-contract",
            "authority_ref": "fixture-authority",
            "owner_ref": "fixture-owner",
            "provider_kind": "approved_read_model",
            "adapter_key": "fixture.hr",
            "capabilities": ["get_by_keys", "event"] if events else ["get_by_keys"],
            "grain": "employee",
            "identity": ["employee_id"],
            "scope_fields": ["tenant_id"],
            "source_revision": "revision",
            "as_of": "as_of",
            "fields": [
                {"field_id": name, **common} for name in ("employee_id", "tenant_id", "revision")
            ]
            + [
                {
                    "field_id": "as_of",
                    **{**common, "type": "timestamp", "timezone": "UTC"},
                }
            ],
            "freshness": {"max_age_seconds": 86400, "timezone": "UTC"},
            "events": events or [],
            "approval_ref": "fixture-approval",
        }
    )


def _descriptor(kind: str, key: str, version: int, input_contract, output_contract):
    return ExtensionDescriptor.model_validate(
        {
            "kind": kind,
            "key": key,
            "version": version,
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


def _metric(key: str, expression, *, result=None, version=1, grain=None):
    return _descriptor(
        "metric",
        key,
        version,
        {
            "root_source": {"key": "synthetic.hr", "version": 1},
            "grain": grain or ["employee_id"],
            "expression": expression,
        },
        result or {"type": "decimal"},
    )


def _function(*, args=None, result=None):
    return _descriptor(
        "function",
        "synthetic.add",
        1,
        {
            "args": args or [{"type": "decimal"}, {"type": "decimal"}],
            "deterministic": True,
            "max_cost": 10,
        },
        result or {"type": "decimal"},
    )


def _snapshot(descriptors, *, source=None):
    return build_catalog_snapshot(
        descriptors,
        [source or _source()],
        implementation_allowlist={
            "function": frozenset({"fixture.function"}),
            "metric": frozenset({"fixture.metric"}),
            "trigger": frozenset({"fixture.trigger"}),
        },
        adapter_allowlist=frozenset({"fixture.hr"}),
        verify_approval=lambda _entry: True,  # Test double, never a production verifier.
    )


def _literal(value="1.0000", type_="decimal"):
    return {"kind": "literal", "type": type_, "value": value}


def _ref(key: str, version=1):
    return {"kind": "metric", "key": key, "version": version}


def _trigger(input_contract, *, output_contract=None):
    return _descriptor(
        "trigger",
        "synthetic.trigger",
        1,
        input_contract,
        output_contract or {"type": "boolean"},
    )


def test_registered_metrics_use_exact_versions_and_generic_hr_fixture():
    base = _metric("synthetic.hr.base", _literal())
    score = _metric(
        "synthetic.performance.score",
        {
            "kind": "function",
            "name": "synthetic.add",
            "version": 1,
            "args": [_ref("synthetic.hr.base"), _literal("2.0000")],
        },
    )
    registry = build_computation_registry(_snapshot([_function(), base, score]))
    assert registry.metric_refs == {
        ("synthetic.hr.base", 1),
        ("synthetic.performance.score", 1),
    }
    assert registry.metric("synthetic.performance.score", 1)[1].type == "decimal"
    with pytest.raises(ContractError, match="CAPABILITY_NOT_READY"):
        registry.metric("synthetic.performance.score", 2)


def test_trigger_registry_validates_exact_event_source_version_and_field() -> None:
    source = _source(
        events=[
            {
                "event_key": "synthetic.changed",
                "version": 1,
                "producer_key": "synthetic.producer",
                "payload_schema": {},
                "idempotency_ref": "synthetic-idempotency",
                "reliability": "transactional_outbox",
            }
        ]
    )
    event = _trigger(
        {
            "type": "field_changed",
            "source_ref": {"key": "synthetic.hr", "version": 1},
            "event_key": "synthetic.changed",
            "event_version": 1,
            "field_ids": ["employee_id"],
            "max_cost": 1,
        }
    )
    schedule = _descriptor(
        "trigger",
        "synthetic.schedule",
        2,
        {"type": "schedule", "max_cost": 1},
        {"type": "boolean"},
    )
    registry = build_computation_registry(_snapshot([event, schedule], source=source))
    assert registry.trigger_refs == {("synthetic.trigger", 1), ("synthetic.schedule", 2)}
    assert registry.trigger("synthetic.trigger", 1).field_ids == ["employee_id"]
    with pytest.raises(ContractError, match="CAPABILITY_NOT_READY"):
        registry.trigger("synthetic.trigger", 2)


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"type": "field_changed", "max_cost": 1}, "EVENT_TRIGGER_SOURCE_REQUIRED"),
        (
            {
                "type": "field_changed",
                "max_cost": 1,
                "source_ref": {"key": "synthetic.hr", "version": 1},
                "event_key": "synthetic.changed",
                "event_version": 1,
            },
            "CHANGED_FIELDS_REQUIRED",
        ),
        (
            {
                "type": "field_changed",
                "max_cost": 1,
                "source_ref": {"key": "synthetic.hr", "version": 1},
                "event_key": "synthetic.changed",
                "event_version": 1,
                "field_ids": ["unknown_field"],
            },
            "TRIGGER_EVENT_NOT_IN_SOURCE",
        ),
        ({"type": "schedule", "max_cost": 0}, "greater_than_equal"),
    ],
)
def test_invalid_trigger_contract_fails_closed(payload, error):
    with pytest.raises((ValueError, ContractError), match=error):
        build_computation_registry(_snapshot([_trigger(payload)]))


def test_trigger_cannot_claim_unknown_source_field_or_non_boolean_output() -> None:
    source = _source(
        events=[
            {
                "event_key": "synthetic.changed",
                "version": 1,
                "producer_key": "synthetic.producer",
                "payload_schema": {},
                "idempotency_ref": "synthetic-idempotency",
                "reliability": "transactional_outbox",
            }
        ]
    )
    payload = {
        "type": "field_changed",
        "source_ref": {"key": "synthetic.hr", "version": 1},
        "event_key": "synthetic.changed",
        "event_version": 1,
        "field_ids": ["unknown_field"],
        "max_cost": 1,
    }
    with pytest.raises(ContractError, match="TRIGGER_FIELD_NOT_IN_SOURCE"):
        build_computation_registry(_snapshot([_trigger(payload)], source=source))
    with pytest.raises(ContractError, match="TRIGGER_EVENT_NOT_IN_SOURCE"):
        build_computation_registry(
            _snapshot(
                [_trigger({**payload, "field_ids": ["employee_id"], "event_version": 2})],
                source=source,
            )
        )
    with pytest.raises(ContractError, match="TRIGGER_OUTPUT_MUST_BE_BOOLEAN"):
        build_computation_registry(
            _snapshot(
                [_trigger({"type": "schedule", "max_cost": 1}, output_contract={"type": "decimal"})]
            )
        )


@pytest.mark.parametrize(
    ("descriptors", "error"),
    [
        ([_metric("synthetic.a", _ref("synthetic.missing"))], "CAPABILITY_NOT_READY"),
        ([_metric("synthetic.a", _ref("synthetic.a"))], "CYCLIC_METRIC_DEPENDENCY"),
        (
            [
                _metric("synthetic.a", _ref("synthetic.b")),
                _metric("synthetic.b", _ref("synthetic.a")),
            ],
            "CYCLIC_METRIC_DEPENDENCY",
        ),
        ([_metric("synthetic.a", _literal(), grain=["unknown_id"])], "METRIC_GRAIN_NOT_IN_SOURCE"),
        (
            [_metric("synthetic.a", _literal(), result={"type": "money", "currency": "USD"})],
            "METRIC_RESULT_TYPE_MISMATCH",
        ),
        (
            [
                _function(),
                _metric(
                    "synthetic.a",
                    {"kind": "function", "name": "synthetic.add", "args": [_literal(), _literal()]},
                ),
            ],
            "UNPINNED_FUNCTION_VERSION",
        ),
        (
            [
                _function(),
                _metric(
                    "synthetic.a",
                    {
                        "kind": "function",
                        "name": "synthetic.add",
                        "version": 1,
                        "args": [_literal()],
                    },
                ),
            ],
            "FUNCTION_ARITY_MISMATCH",
        ),
        (
            [
                _function(),
                _metric(
                    "synthetic.a",
                    {
                        "kind": "function",
                        "name": "synthetic.add",
                        "version": 1,
                        "args": [_literal(value="x", type_="string"), _literal()],
                    },
                ),
            ],
            "FUNCTION_ARGUMENT_TYPE_MISMATCH",
        ),
        (
            [_metric("synthetic.a", {"kind": "literal", "type": "null", "value": None})],
            "METRIC_RESULT_TYPE_MISMATCH",
        ),
    ],
)
def test_invalid_metric_graph_or_signature_fails_closed(descriptors, error):
    with pytest.raises(ContractError, match=error):
        build_computation_registry(_snapshot(descriptors))


def test_non_deterministic_function_and_missing_currency_are_rejected():
    function = _function()
    invalid = deepcopy(function.input_contract)
    invalid["deterministic"] = False
    with pytest.raises(ValueError, match="deterministic"):
        build_computation_registry(
            _snapshot(
                [_function(args=invalid["args"]).model_copy(update={"input_contract": invalid})]
            )
        )
    with pytest.raises(ValueError, match="MONEY_CURRENCY_REQUIRED"):
        build_computation_registry(_snapshot([_function(result={"type": "money"})]))


def test_approved_reference_does_not_replace_catalog_admission():
    with pytest.raises(ContractError, match="APPROVAL_VERIFIER_REQUIRED"):
        build_catalog_snapshot(
            [_function()],
            [_source()],
            implementation_allowlist={"function": frozenset({"fixture.function"})},
            adapter_allowlist=frozenset({"fixture.hr"}),
            verify_approval=None,
        )


def test_catalog_mutation_is_detected_on_later_typed_lookup():
    snapshot = _snapshot([_function()])
    registry = build_computation_registry(snapshot)
    snapshot.extensions[("function", "synthetic.add", 1)].input_contract["max_cost"] = 999
    with pytest.raises(ContractError, match="CATALOG_SNAPSHOT_MUTATED"):
        registry.function("synthetic.add", 1)

    source_snapshot = _snapshot([_metric("synthetic.a", _literal())])
    source_registry = build_computation_registry(source_snapshot)
    source_snapshot.sources[("synthetic.hr", 1)].fields[0].operators.append("eq")
    with pytest.raises(ContractError, match="CATALOG_SNAPSHOT_MUTATED"):
        source_registry.metric("synthetic.a", 1)


def test_metric_dependency_depth_limit_and_exact_version():
    descriptors = [
        _metric(f"synthetic.depth.{index}", _ref(f"synthetic.depth.{index + 1}"))
        for index in range(17)
    ]
    descriptors.append(_metric("synthetic.depth.17", _literal()))
    with pytest.raises(ContractError, match="METRIC_DAG_LIMIT"):
        build_computation_registry(_snapshot(descriptors))
    with pytest.raises(ContractError, match="CAPABILITY_NOT_READY"):
        build_computation_registry(
            _snapshot(
                [
                    _metric("synthetic.a", _ref("synthetic.b", version=2)),
                    _metric("synthetic.b", _literal()),
                ]
            )
        )


def test_function_units_and_currency_cannot_be_silently_mixed():
    money = {"type": "money", "currency": "USD"}
    function = _function(args=[money, money], result=money)
    expression = {
        "kind": "function",
        "name": "synthetic.add",
        "version": 1,
        "args": [
            {"kind": "literal", "type": "money", "value": "2.0000", "currency": "USD"},
            {"kind": "literal", "type": "money", "value": "3.0000", "currency": "EUR"},
        ],
    }
    with pytest.raises(ContractError, match="FUNCTION_ARGUMENT_TYPE_MISMATCH"):
        build_computation_registry(
            _snapshot([function, _metric("synthetic.a", expression, result=money)])
        )
