"""Offline relationship shape checks; no join, resolver or business read."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field

from app.modules.automation.catalog import CatalogSnapshot
from app.modules.automation.contracts import ContractError, ContractModel, StableKey
from app.modules.automation.expressions import VersionedRef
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
    resolver_refs: frozenset[tuple[str, int, str, int]]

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

    def resolver(
        self, source_key: str, source_version: int, role_key: str, resolver_version: int
    ) -> RecipientResolverInput:
        if (source_key, source_version, role_key, resolver_version) not in self.resolver_refs:
            raise ContractError("RESOLVER_NOT_READY")
        source = self.catalog.source(source_key, source_version)
        role = next((item for item in source.recipient_roles if item.role_key == role_key), None)
        if role is None:
            raise ContractError("RESOLVER_NOT_READY")
        descriptor = self.catalog.extension(
            "recipient_resolver", role.resolver_key, resolver_version
        )
        return RecipientResolverInput.model_validate(descriptor.input_contract)


class RecipientResolverInput(ContractModel):
    source_ref: VersionedRef
    role_key: StableKey
    scope_fields: list[StableKey] = Field(min_length=1, max_length=16)
    output_identity: Literal["internal_employee_id"]
    max_recipients: Annotated[int, Field(ge=1, le=100)]


class RecipientResolverOutput(ContractModel):
    type: Literal["internal_employee_ids"]


def build_relation_registry(catalog: CatalogSnapshot) -> RelationRegistry:
    """Reject joins that cannot prove tenant isolation and stated cardinality.

    This checks declarations only. Mapping authority, field permission, real
    scope resolution and reverse-locator behavior require separate approval.
    """
    refs: set[tuple[str, int, str]] = set()
    resolver_refs: set[tuple[str, int, str, int]] = set()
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
        for role in source.recipient_roles:
            candidates = [
                entry
                for (kind, key, _), entry in catalog.extensions.items()
                if kind == "recipient_resolver" and key == role.resolver_key
            ]
            if len(candidates) != 1:
                raise ContractError("RESOLVER_VERSION_AMBIGUOUS_OR_MISSING")
            descriptor = catalog.extension(
                "recipient_resolver", role.resolver_key, candidates[0].version
            )
            contract = RecipientResolverInput.model_validate(descriptor.input_contract)
            RecipientResolverOutput.model_validate(descriptor.output_contract)
            if (
                contract.source_ref.key != source_key
                or contract.source_ref.version != version
                or contract.role_key != role.role_key
                or set(contract.scope_fields) != set(source.scope_fields)
                or len(contract.scope_fields) != len(source.scope_fields)
                or role.permission_ref not in descriptor.permission_refs
            ):
                raise ContractError("RESOLVER_SCOPE_OR_ROLE_MISMATCH")
            resolver_refs.add((source_key, version, role.role_key, descriptor.version))
    return RelationRegistry(
        catalog=catalog, refs=frozenset(refs), resolver_refs=frozenset(resolver_refs)
    )
