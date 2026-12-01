"""Source manifest declaration; no source registration, reads or authorization."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, JsonValue, field_validator, model_validator

from app.modules.automation.contracts import (
    ContractError,
    ContractModel,
    StableKey,
    Version,
    canonical_json,
)
from app.modules.automation.expressions import VersionedRef
from app.modules.automation.rule_spec import KeyList, Nonempty, timezone_name, unique

Capability = Literal[
    "scan", "get_by_keys", "history", "event", "change_cursor", "aggregate", "relations"
]
Lifecycle = Literal["candidate", "approved", "deprecated", "blocked"]


class FieldSpec(ContractModel):
    field_id: StableKey
    label: Nonempty
    dictionary_ref: Nonempty
    type: Literal[
        "integer",
        "decimal",
        "percent",
        "money",
        "string",
        "enum",
        "id",
        "boolean",
        "date",
        "timestamp",
        "duration",
        "list",
    ]
    nullable: bool
    unit: StableKey | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    currency_field: StableKey | None = None
    enum_version: Version | None = None
    enum_values: list[str] = Field(default_factory=list, max_length=100)
    precision: Annotated[int, Field(ge=0, le=38)] | None = None
    timezone: Nonempty | None = None
    null_semantics: Nonempty | None = None
    lineage_ref: Nonempty | None = None
    owner_ref: Nonempty | None = None
    operators: list[StableKey] = Field(default_factory=list, max_length=64)
    can_filter: bool = False
    can_aggregate: bool = False
    can_send: bool = False
    sensitivity: Nonempty
    field_permission: Nonempty

    @model_validator(mode="after")
    def validate_field(self) -> FieldSpec:
        unique(self.operators)
        unique(self.enum_values)
        if self.type == "money" and (self.currency is None) == (self.currency_field is None):
            raise ValueError("MONEY_CURRENCY_REQUIRED")
        if self.type != "money" and (self.currency or self.currency_field):
            raise ValueError("UNEXPECTED_CURRENCY")
        if self.type == "percent" and self.unit not in {"ratio", "percentage_point"}:
            raise ValueError("PERCENT_UNIT_REQUIRED")
        if self.type == "enum" and (self.enum_version is None or not self.enum_values):
            raise ValueError("ENUM_CONTRACT_REQUIRED")
        return self


class KeyPair(ContractModel):
    source_field: StableKey
    target_field: StableKey


class Relationship(ContractModel):
    relation_key: StableKey
    target: VersionedRef
    key_pairs: list[KeyPair] = Field(min_length=1, max_length=16)
    scope_pairs: list[KeyPair] = Field(min_length=1, max_length=16)
    cardinality: Literal["1:1", "1:N", "N:1", "N:M"]
    mapping_ref: Nonempty
    direction: Literal["forward", "bidirectional"] = "forward"
    reverse_locator_key: StableKey | None = None
    aggregation_ref: StableKey | None = None
    ambiguity_policy: Literal["unknown", "block"] = "unknown"

    @model_validator(mode="after")
    def validate_relationship(self) -> Relationship:
        for pairs in (self.key_pairs, self.scope_pairs):
            unique([pair.source_field for pair in pairs])
            unique([pair.target_field for pair in pairs])
        if self.direction == "bidirectional" and self.reverse_locator_key is None:
            raise ValueError("REVERSE_LOCATOR_REQUIRED")
        return self


class RecipientRole(ContractModel):
    role_key: StableKey
    resolver_key: StableKey
    missing: Literal["block", "skip"] = "block"
    multiple: Literal["all", "block"] = "all"
    permission_ref: Nonempty | None = None


class EventSpec(ContractModel):
    event_key: StableKey
    version: Version
    producer_key: StableKey
    payload_schema: dict[str, JsonValue]
    idempotency_ref: Nonempty
    revision_order_ref: Nonempty | None = None
    reliability: Literal["transactional_outbox", "replayable_bridge", "snapshot_only"]


class Freshness(ContractModel):
    max_age_seconds: Annotated[int, Field(gt=0, le=31_536_000)]
    timezone: Nonempty
    missing_policy: Literal["unknown", "block"] = "unknown"
    late_policy: Literal["ignore_older", "reconcile"] = "ignore_older"
    deletion_policy: Literal["unavailable", "tombstone"] = "unavailable"


class SourceLimits(ContractModel):
    max_page: Annotated[int, Field(ge=1, le=1000)] = 500
    max_scan: Annotated[int, Field(ge=1, le=1_000_000)] = 10_000
    timeout_seconds: Annotated[int, Field(ge=1, le=300)] = 30
    history_days: Annotated[int, Field(ge=0, le=365)] = 0
    max_join_fanout: Annotated[int, Field(ge=1, le=1000)] = 100

    @model_validator(mode="after")
    def validate_limits(self) -> SourceLimits:
        if self.max_page > self.max_scan:
            raise ValueError("PAGE_EXCEEDS_SCAN_LIMIT")
        return self


class SourceManifest(ContractModel):
    schema_version: Literal[1]
    source_key: StableKey
    version: Version
    lifecycle: Lifecycle = "candidate"
    contract_ref: Nonempty
    authority_ref: Nonempty
    owner_ref: Nonempty
    provider_kind: Literal["approved_read_model", "approved_view", "registered_event"]
    adapter_key: StableKey
    capabilities: list[Capability] = Field(min_length=1, max_length=7)
    grain: StableKey
    identity: KeyList
    scope_fields: KeyList
    source_revision: StableKey | None = None
    as_of: StableKey | None = None
    fields: list[FieldSpec] = Field(min_length=1, max_length=500)
    relationships: list[Relationship] = Field(default_factory=list, max_length=100)
    recipient_roles: list[RecipientRole] = Field(default_factory=list, max_length=100)
    events: list[EventSpec] = Field(default_factory=list, max_length=100)
    freshness: Freshness
    limits: SourceLimits = Field(default_factory=SourceLimits)
    approval_ref: Nonempty | None = None
    compatibility: Literal["compatible", "breaking"] = "breaking"
    replacement_key: StableKey | None = None

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_schema_version(cls, value: JsonValue) -> JsonValue:
        if type(value) is not int or value != 1:
            raise ValueError("UNSUPPORTED_SCHEMA_VERSION")
        return value

    @model_validator(mode="after")
    def validate_manifest(self) -> SourceManifest:
        unique(self.capabilities)
        unique(self.identity)
        unique(self.scope_fields)
        unique([field.field_id for field in self.fields])
        unique([relation.relation_key for relation in self.relationships])
        unique([role.role_key for role in self.recipient_roles])
        if len({(event.event_key, event.version) for event in self.events}) != len(self.events):
            raise ValueError("DUPLICATE_EVENT")
        if self.events and "event" not in self.capabilities:
            raise ValueError("EVENT_CAPABILITY_REQUIRED")
        if self.relationships and "relations" not in self.capabilities:
            raise ValueError("RELATION_CAPABILITY_REQUIRED")
        if self.lifecycle == "approved":
            self.validate_publishable_shape()
        canonical_json(self.model_dump(mode="json"))
        return self

    def validate_publishable_shape(self) -> None:
        # Structural prerequisites only. Approval references are NOT proof of authorization.
        refs = [self.contract_ref, self.authority_ref, self.owner_ref, self.approval_ref]
        for field in self.fields:
            refs.extend(
                [field.dictionary_ref, field.field_permission, field.lineage_ref, field.owner_ref]
            )
            if field.nullable:
                refs.append(field.null_semantics)
        refs.extend(role.permission_ref for role in self.recipient_roles)
        if any(
            not ref or not ref.strip() or ref.strip().lower().startswith("pending") for ref in refs
        ):
            raise ValueError("SOURCE_EVIDENCE_REQUIRED")
        timezone_name(self.freshness.timezone)
        fields = {field.field_id: field for field in self.fields}
        for key in self.identity + self.scope_fields:
            if key not in fields or fields[key].nullable:
                raise ValueError("INVALID_IDENTITY_OR_SCOPE_FIELD")
        if not self.source_revision or not self.as_of:
            raise ValueError("SOURCE_REVISION_AND_AS_OF_REQUIRED")
        if self.source_revision not in fields or self.as_of not in fields:
            raise ValueError("SOURCE_REVISION_OR_AS_OF_FIELD_MISSING")
        if fields[self.as_of].type != "timestamp":
            raise ValueError("AS_OF_TIMESTAMP_REQUIRED")
        for field in self.fields:
            if field.currency_field and field.currency_field not in fields:
                raise ValueError("CURRENCY_FIELD_MISSING")
        for relation in self.relationships:
            for pair in relation.key_pairs + relation.scope_pairs:
                if pair.source_field not in fields or fields[pair.source_field].nullable:
                    raise ValueError("INVALID_RELATION_FIELD")
        if self.events and any(event.reliability == "snapshot_only" for event in self.events):
            raise ValueError("EVENT_RELIABILITY_REQUIRED")


def parse_manifest(value: JsonValue) -> SourceManifest:
    """Validate declared structure; verify registry evidence/permission outside this function."""
    canonical_json(value)
    if not isinstance(value, dict):
        raise ContractError("MANIFEST_OBJECT_REQUIRED")
    return SourceManifest.model_validate(value)
