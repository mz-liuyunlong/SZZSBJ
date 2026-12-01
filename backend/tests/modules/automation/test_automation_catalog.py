"""Synthetic catalog admission checks; approvals here are test doubles only."""

from copy import deepcopy

import pytest

from app.modules.automation.catalog import build_catalog_snapshot
from app.modules.automation.contracts import ContractError, ExtensionDescriptor
from app.modules.automation.manifest import SourceManifest


def descriptor(**overrides) -> ExtensionDescriptor:
    return ExtensionDescriptor.model_validate(
        {
            "kind": "function",
            "key": "synthetic.performance_score",
            "version": 1,
            "schema_version": 1,
            "owner_ref": "synthetic-owner",
            "approval_ref": "synthetic-approval",
            "config_schema": {},
            "input_contract": {},
            "output_contract": {},
            "compatibility": "compatible",
            "implementation_ref": "fixture.score",
            "lifecycle": "approved",
            **overrides,
        }
    )


def manifest(**overrides) -> SourceManifest:
    field = {
        "label": "Synthetic field",
        "dictionary_ref": "synthetic-dictionary",
        "type": "id",
        "nullable": False,
        "lineage_ref": "synthetic-lineage",
        "owner_ref": "synthetic-owner",
        "sensitivity": "internal",
        "field_permission": "synthetic-read",
    }
    data = {
        "schema_version": 1,
        "source_key": "synthetic.hr.employee",
        "version": 1,
        "lifecycle": "approved",
        "contract_ref": "synthetic-contract",
        "authority_ref": "synthetic-authority",
        "owner_ref": "synthetic-owner",
        "provider_kind": "approved_read_model",
        "adapter_key": "fixture.hr",
        "capabilities": ["get_by_keys"],
        "grain": "employee",
        "identity": ["employee_id"],
        "scope_fields": ["tenant_id"],
        "source_revision": "revision",
        "as_of": "as_of",
        "fields": [
            {"field_id": "employee_id", **field},
            {"field_id": "tenant_id", **field},
            {"field_id": "revision", **field},
            {
                "field_id": "as_of",
                **{**field, "type": "timestamp", "timezone": "UTC"},
            },
        ],
        "freshness": {"max_age_seconds": 86400, "timezone": "UTC"},
        "approval_ref": "synthetic-approval",
    }
    data.update(overrides)
    return SourceManifest.model_validate(data)


def catalog(*, extensions=None, sources=None, verifier=None, allow_adapter=True):
    return build_catalog_snapshot(
        extensions if extensions is not None else [descriptor()],
        sources if sources is not None else [manifest()],
        implementation_allowlist={"function": frozenset({"fixture.score"})},
        adapter_allowlist=frozenset({"fixture.hr"}) if allow_adapter else frozenset(),
        verify_approval=verifier,
    )


def test_exact_version_catalog_is_generic_and_deterministic():
    snapshot = catalog(verifier=lambda _entry: True)
    assert snapshot.extension("function", "synthetic.performance_score", 1).version == 1
    assert snapshot.source("synthetic.hr.employee", 1).grain == "employee"
    assert len(snapshot.hashes[("source", "synthetic.hr.employee", 1)]) == 64
    with pytest.raises(ContractError, match="CAPABILITY_NOT_READY"):
        snapshot.source("synthetic.hr.employee", 2)
    with pytest.raises(ContractError, match="CAPABILITY_NOT_READY"):
        snapshot.extension("function", "synthetic.performance_score", 2)


def test_approval_reference_alone_does_not_admit_capability():
    with pytest.raises(ContractError, match="APPROVAL_VERIFIER_REQUIRED"):
        catalog()
    with pytest.raises(ContractError, match="CAPABILITY_NOT_APPROVED"):
        catalog(verifier=lambda _entry: False)
    with pytest.raises(ContractError, match="SOURCE_NOT_APPROVED"):
        catalog(extensions=[], verifier=lambda _entry: False)
    with pytest.raises(ContractError, match="CAPABILITY_NOT_APPROVED"):
        catalog(extensions=[descriptor(lifecycle="candidate")], verifier=lambda _entry: True)


def test_allowlists_and_duplicates_fail_closed():
    with pytest.raises(ContractError, match="IMPLEMENTATION_NOT_ALLOWLISTED"):
        catalog(
            extensions=[descriptor(implementation_ref="fixture.unknown")], verifier=lambda _: True
        )
    with pytest.raises(ContractError, match="ADAPTER_NOT_ALLOWLISTED"):
        catalog(verifier=lambda _: True, allow_adapter=False)
    with pytest.raises(ContractError, match="DUPLICATE_EXTENSION_VERSION"):
        catalog(extensions=[descriptor(), descriptor()], verifier=lambda _: True)
    with pytest.raises(ContractError, match="DUPLICATE_SOURCE_VERSION"):
        catalog(extensions=[], sources=[manifest(), deepcopy(manifest())], verifier=lambda _: True)


def test_verifier_failure_is_a_safe_error_code():
    def fail(_entry):
        raise RuntimeError("synthetic secret must stay hidden")

    with pytest.raises(ContractError, match="APPROVAL_VERIFICATION_FAILED") as error:
        catalog(verifier=fail)
    assert "secret" not in str(error.value)


def test_catalog_detects_mutated_nested_contract_after_snapshot():
    snapshot = catalog(verifier=lambda _: True)
    snapshot.sources[("synthetic.hr.employee", 1)].fields[0].operators.append("eq")
    with pytest.raises(ContractError, match="CATALOG_SNAPSHOT_MUTATED"):
        snapshot.source("synthetic.hr.employee", 1)
    snapshot.extensions[("function", "synthetic.performance_score", 1)].config_schema["x"] = "y"
    with pytest.raises(ContractError, match="CATALOG_SNAPSHOT_MUTATED"):
        snapshot.extension("function", "synthetic.performance_score", 1)


def test_source_descriptor_cannot_silently_replace_source_manifest_hash():
    with pytest.raises(ContractError, match="DUPLICATE_SOURCE_VERSION"):
        build_catalog_snapshot(
            [
                descriptor(
                    kind="source", key="synthetic.hr.employee", implementation_ref="fixture.hr"
                )
            ],
            [manifest()],
            implementation_allowlist={"source": frozenset({"fixture.hr"})},
            adapter_allowlist=frozenset({"fixture.hr"}),
            verify_approval=lambda _: True,
        )
