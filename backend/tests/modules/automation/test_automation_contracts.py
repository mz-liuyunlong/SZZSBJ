"""Isolated automation contract tests; no database or external provider."""

import pytest
from pydantic import ValidationError

from app.modules.automation.contracts import (
    MAX_CONFIG_BYTES,
    ContractError,
    ExtensionDescriptor,
    canonical_json,
    config_hash,
)


def descriptor(**overrides):
    return {
        "kind": "source",
        "key": "hr.employee_contract",
        "version": 1,
        "schema_version": 1,
        "owner_ref": "fixture-owner",
        "config_schema": {"type": "object"},
        "input_contract": {},
        "output_contract": {},
        "compatibility": "compatible",
        "implementation_ref": "fixture.hr",
        **overrides,
    }


def test_hash_is_stable_and_arrays_are_ordered():
    assert canonical_json({"b": 2, "a": "中文"}) == '{"a":"中文","b":2}'.encode()
    assert config_hash({"b": 2, "a": 1}) == config_hash({"a": 1, "b": 2})
    assert config_hash([1, 2]) != config_hash([2, 1])
    assert config_hash("1.00") != config_hash("1.0")


@pytest.mark.parametrize("value", [1.25, float("nan"), {1: "x"}, (1, 2)])
def test_reject_noncanonical_values(value):
    with pytest.raises(ContractError):
        canonical_json(value)


def test_reject_limits_and_cycles():
    with pytest.raises(ContractError, match="CONFIG_SIZE_LIMIT"):
        canonical_json("a" * MAX_CONFIG_BYTES)
    cyclic = []
    cyclic.append(cyclic)
    with pytest.raises(ContractError, match="CONFIG_COMPLEXITY_LIMIT"):
        canonical_json(cyclic)


def test_unknown_business_descriptor_requires_no_business_enum():
    model = ExtensionDescriptor.model_validate(descriptor())
    assert model.key == "hr.employee_contract"
    assert model.lifecycle == "candidate"
    approved = ExtensionDescriptor.model_validate(
        descriptor(lifecycle="approved", approval_ref="fixture-approval")
    )
    assert approved.lifecycle == "approved"
    assert ExtensionDescriptor.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"version": True},
        {"version": 0},
        {"schema_version": 2},
        {"schema_version": True},
        {"kind": "unknown"},
        {"key": "HR Employee"},
        {"owner_ref": " "},
        {"lifecycle": "approved"},
        {"lifecycle": "approved", "approval_ref": " "},
        {"capabilities": ["scan", "scan"]},
        {"permission_refs": [" "]},
        {"permission_refs": ["read", "read"]},
        {"unexpected": True},
        {"config_schema": {"default": 1.5}},
    ],
)
def test_invalid_descriptors_are_rejected(overrides):
    with pytest.raises(ValidationError):
        ExtensionDescriptor.model_validate(descriptor(**overrides))
