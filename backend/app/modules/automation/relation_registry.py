"""Offline relationship shape checks; no join, resolver or business read."""

from __future__ import annotations

from dataclasses import dataclass

from app.modules.automation.catalog import CatalogSnapshot
from app.modules.automation.contracts import ContractError
from app.modules.automation.manifest import FieldSpec, Relationship


def _compatible_keys(left: FieldSpec, right: FieldSpec) -> bool:
    return (
        left.type == right.type
        and left.unit == right.unit
        and left.currency == right.currency
        and left.currency_field is None
        and right.currency_field is None
        and left.enum_version == right.enum_version
        and left.timezone == right.timezone
    )


@dataclass(frozen=True, slots=True)
class RelationRegistry:
    """Only exact source versions from an approved catalog can be looked up."""

    catalog: CatalogSnapshot
    refs: frozenset[tuple[str, int, str]]

    def relation(self, source_key: str, source_version: int, relation_key: str) -> Relationship:
        identity = (source_key, source_version, relation_key)
        if identity not in self.refs:
            raise ContractError("RELATION_NOT_READY")
        source = self.catalog.source(source_key, source_version)
        for relation in source.relationships:
            if relation.relation_key == relation_key:
                self.catalog.source(relation.target.key, relation.target.version)
                return relation
        raise ContractError("RELATION_NOT_READY")


def build_relation_registry(catalog: CatalogSnapshot) -> RelationRegistry:
    """Reject joins that cannot prove tenant isolation and stated cardinality.

    This checks declarations only. Mapping authority, field permission, real
    scope resolution and reverse-locator behavior require separate approval.
    """
    refs: set[tuple[str, int, str]] = set()
    for (source_key, version), source in catalog.sources.items():
        source = catalog.source(source_key, version)
        source_fields = {field.field_id: field for field in source.fields}
        for relation in source.relationships:
            if len(refs) >= 500:
                raise ContractError("RELATION_REGISTRY_LIMIT")
            target = catalog.source(relation.target.key, relation.target.version)
            target_fields = {field.field_id: field for field in target.fields}
            if relation.cardinality == "N:M":
                raise ContractError("MANY_TO_MANY_NOT_READY")
            if {pair.source_field for pair in relation.scope_pairs} != set(source.scope_fields):
                raise ContractError("SOURCE_SCOPE_MAPPING_INCOMPLETE")
            if {pair.target_field for pair in relation.scope_pairs} != set(target.scope_fields):
                raise ContractError("TARGET_SCOPE_MAPPING_INCOMPLETE")
            for pair in relation.scope_pairs + relation.key_pairs:
                left = source_fields.get(pair.source_field)
                right = target_fields.get(pair.target_field)
                if (
                    left is None
                    or right is None
                    or left.nullable
                    or right.nullable
                    or not _compatible_keys(left, right)
                ):
                    raise ContractError("RELATION_KEY_TYPE_MISMATCH")
            source_join = {pair.source_field for pair in relation.key_pairs + relation.scope_pairs}
            target_join = {pair.target_field for pair in relation.key_pairs + relation.scope_pairs}
            if relation.cardinality in {"1:1", "1:N"} and not set(source.identity).issubset(
                source_join
            ):
                raise ContractError("SOURCE_UNIQUENESS_NOT_PROVEN")
            if relation.cardinality in {"1:1", "N:1"} and not set(target.identity).issubset(
                target_join
            ):
                raise ContractError("TARGET_UNIQUENESS_NOT_PROVEN")
            refs.add((source_key, version, relation.relation_key))
    return RelationRegistry(catalog=catalog, refs=frozenset(refs))
