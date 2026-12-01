"""Synthetic relationship declarations; no actual business join is performed."""

from copy import deepcopy

import pytest

from app.modules.automation.catalog import build_catalog_snapshot
from app.modules.automation.contracts import ContractError
from app.modules.automation.manifest import SourceManifest
from app.modules.automation.relation_registry import build_relation_registry


def _field(name, type_="id"):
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


def _relationship(cardinality="1:1"):
    return {
        "relation_key": "synthetic.child",
        "target": {"key": "synthetic.target", "version": 1},
        "key_pairs": [{"source_field": "item_id", "target_field": "item_id"}],
        "scope_pairs": [{"source_field": "tenant_id", "target_field": "tenant_id"}],
        "cardinality": cardinality,
        "mapping_ref": "fixture-mapping",
    }


def _source(key, *, identity="item_id", relationship=None, extra_fields=()):
    fields = [
        _field("item_id"),
        _field("tenant_id"),
        _field("revision"),
        _field("as_of", "timestamp"),
    ] + [_field(name, type_) for name, type_ in extra_fields]
    return SourceManifest.model_validate(
        {
            "schema_version": 1,
            "source_key": key,
            "version": 1,
            "lifecycle": "approved",
            "contract_ref": "fixture-contract",
            "authority_ref": "fixture-authority",
            "owner_ref": "fixture-owner",
            "provider_kind": "approved_read_model",
            "adapter_key": f"fixture.{key.rsplit('.', 1)[-1]}",
            "capabilities": ["get_by_keys", "relations"] if relationship else ["get_by_keys"],
            "grain": "item",
            "identity": [identity],
            "scope_fields": ["tenant_id"],
            "source_revision": "revision",
            "as_of": "as_of",
            "fields": fields,
            "relationships": [relationship] if relationship else [],
            "freshness": {"max_age_seconds": 3600, "timezone": "UTC"},
            "approval_ref": "fixture-approval",
        }
    )


def _snapshot(relation=None, *, target_identity="item_id", target_fields=()):
    return build_catalog_snapshot(
        [],
        [
            _source("synthetic.root", relationship=relation),
            _source("synthetic.target", identity=target_identity, extra_fields=target_fields),
        ],
        implementation_allowlist={},
        adapter_allowlist=frozenset({"fixture.root", "fixture.target"}),
        verify_approval=lambda _entry: True,  # Synthetic test double only.
    )


def test_exact_approved_relation_can_be_loaded_and_mutation_is_detected():
    snapshot = _snapshot(_relationship())
    registry = build_relation_registry(snapshot)
    assert registry.relation("synthetic.root", 1, "synthetic.child").cardinality == "1:1"
    with pytest.raises(ContractError, match="RELATION_NOT_READY"):
        registry.relation("synthetic.root", 2, "synthetic.child")
    pairs = snapshot.sources[("synthetic.root", 1)].relationships[0].key_pairs
    pairs.append(pairs[0])
    with pytest.raises(ContractError, match="CATALOG_SNAPSHOT_MUTATED"):
        registry.relation("synthetic.root", 1, "synthetic.child")


def test_one_to_many_and_many_to_one_shapes():
    one_to_many = _relationship("1:N")
    one_to_many["key_pairs"][0]["target_field"] = "parent_id"
    registry = build_relation_registry(
        _snapshot(
            one_to_many,
            target_identity="order_id",
            target_fields=(("parent_id", "id"), ("order_id", "id")),
        )
    )
    assert registry.relation("synthetic.root", 1, "synthetic.child").cardinality == "1:N"

    many_to_one = _relationship("N:1")
    many_to_one["key_pairs"][0]["source_field"] = "parent_id"
    snapshot = build_catalog_snapshot(
        [],
        [
            _source(
                "synthetic.root",
                identity="order_id",
                relationship=many_to_one,
                extra_fields=(("parent_id", "id"), ("order_id", "id")),
            ),
            _source("synthetic.target"),
        ],
        implementation_allowlist={},
        adapter_allowlist=frozenset({"fixture.root", "fixture.target"}),
        verify_approval=lambda _entry: True,
    )
    assert (
        build_relation_registry(snapshot)
        .relation("synthetic.root", 1, "synthetic.child")
        .cardinality
        == "N:1"
    )


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("missing_scope", "SOURCE_SCOPE_MAPPING_INCOMPLETE"),
        ("missing_target_scope", "TARGET_SCOPE_MAPPING_INCOMPLETE"),
        ("wrong_type", "RELATION_KEY_TYPE_MISMATCH"),
        ("target_not_unique", "TARGET_UNIQUENESS_NOT_PROVEN"),
        ("many_to_many", "MANY_TO_MANY_NOT_READY"),
        ("unknown_target", "CAPABILITY_NOT_READY"),
    ],
)
def test_unsafe_relation_shapes_fail_closed(change, error):
    relation = deepcopy(_relationship())
    target_identity = "item_id"
    target_fields = ()
    if change == "missing_scope":
        relation["scope_pairs"][0]["source_field"] = "revision"
    elif change == "missing_target_scope":
        relation["scope_pairs"][0]["target_field"] = "revision"
    elif change == "wrong_type":
        relation["key_pairs"][0]["target_field"] = "quantity"
        target_fields = (("quantity", "integer"),)
    elif change == "target_not_unique":
        target_identity = "order_id"
        target_fields = (("order_id", "id"),)
    elif change == "many_to_many":
        relation["cardinality"] = "N:M"
    else:
        relation["target"]["version"] = 2
    with pytest.raises(ContractError, match=error):
        build_relation_registry(
            _snapshot(relation, target_identity=target_identity, target_fields=target_fields)
        )
