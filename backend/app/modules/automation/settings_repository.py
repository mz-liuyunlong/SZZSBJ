"""Transaction-scoped automation policy storage; no activation or outbound API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError, config_hash


@dataclass(frozen=True, slots=True)
class RuntimeSwitches:
    runtime_enabled: bool = False
    outbound_enabled: bool = False
    revision: int = 0


class IsolatedQuotaPolicy(BaseModel):
    """Development limits only; storing them never enables a runtime."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    source_chunk_rows: int = Field(ge=1, le=1_000)
    source_query_timeout_seconds: int = Field(ge=1, le=300)
    max_objects_per_run: int = Field(ge=1, le=1_000_000)

    @model_validator(mode="after")
    def validate_run_size(self) -> IsolatedQuotaPolicy:
        if self.source_chunk_rows > self.max_objects_per_run:
            raise ValueError("CHUNK_EXCEEDS_RUN_LIMIT")
        return self


class IsolatedRetentionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    preview_detail_days: int = Field(ge=1, le=365)
    run_detail_days: int = Field(ge=1, le=3_650)
    audit_summary_days: int = Field(ge=1, le=3_650)

    @model_validator(mode="after")
    def validate_retention_order(self) -> IsolatedRetentionPolicy:
        if not (self.preview_detail_days <= self.run_detail_days <= self.audit_summary_days):
            raise ValueError("INVALID_RETENTION_ORDER")
        return self


@dataclass(frozen=True, slots=True)
class SavedPolicy:
    revision: int
    policy_version: int
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class PolicySnapshot:
    revision: int
    policy_version: int
    quotas: IsolatedQuotaPolicy
    retention: IsolatedRetentionPolicy
    config_hash: str


def read_runtime_switches(session: Session) -> RuntimeSwitches:
    """Missing or incomplete configuration is disabled, never implicitly on."""
    row = session.execute(
        text("""
        SELECT runtime_enabled, global_outbound_enabled, revision
        FROM automation_settings WHERE singleton_key = 'global'
    """)
    ).one_or_none()
    if row is None:
        return RuntimeSwitches()
    if row.runtime_enabled is None or row.global_outbound_enabled is None:
        raise ContractError("AUTOMATION_SETTINGS_INCOMPLETE")
    return RuntimeSwitches(
        bool(row.runtime_enabled), bool(row.global_outbound_enabled), int(row.revision)
    )


def read_policy_snapshot(session: Session) -> PolicySnapshot | None:
    """Read a typed saved policy; an unconfigured singleton has no policy."""
    row = session.execute(
        text("""
            SELECT revision, policy_version, quotas, retention_policy
            FROM automation_settings WHERE singleton_key = 'global'
        """)
    ).one_or_none()
    if row is None:
        return None
    if not row.quotas and not row.retention_policy:
        return None
    try:
        quotas = IsolatedQuotaPolicy.model_validate(row.quotas)
        retention = IsolatedRetentionPolicy.model_validate(row.retention_policy)
    except ValidationError as exc:
        raise ContractError("INVALID_STORED_POLICY") from exc
    return PolicySnapshot(
        revision=int(row.revision),
        policy_version=int(row.policy_version),
        quotas=quotas,
        retention=retention,
        config_hash=config_hash(
            {
                "quotas": quotas.model_dump(mode="json"),
                "retention": retention.model_dump(mode="json"),
            }
        ),
    )


def initialize_disabled_settings(
    session: Session, *, actor_ref: str, request_id: str
) -> RuntimeSwitches:
    """Idempotently create the disabled singleton in the caller's transaction."""
    if any(
        not value or value != value.strip() or len(value) > 200 for value in (actor_ref, request_id)
    ):
        raise ContractError("INVALID_SETTINGS_COMMAND")
    settings_id = uuid4()
    inserted = session.execute(
        text("""
            INSERT INTO automation_settings (
                id, singleton_key, runtime_enabled, global_outbound_enabled,
                created_by, updated_by
            ) VALUES (:id, 'global', false, false, :actor, :actor)
            ON CONFLICT (singleton_key) DO NOTHING RETURNING id
        """),
        {"id": settings_id, "actor": actor_ref},
    ).scalar_one_or_none()
    if inserted is not None:
        session.execute(
            text("""
                INSERT INTO automation_audit_events (
                    id, actor_ref, actor_kind, operation, resource_type,
                    resource_id, after_version, request_id, outcome,
                    redacted_details
                ) VALUES (
                    :id, :actor, 'user', 'initialize_disabled_settings',
                    'settings', :settings_id, '1', :request_id, 'succeeded',
                    '{}'::jsonb
                )
            """),
            {
                "id": uuid4(),
                "actor": actor_ref,
                "settings_id": str(settings_id),
                "request_id": request_id,
            },
        )
    return read_runtime_switches(session)


def save_disabled_policy(
    session: Session,
    *,
    expected_revision: int,
    quotas: IsolatedQuotaPolicy,
    retention: IsolatedRetentionPolicy,
    actor_ref: str,
    request_id: str,
    idempotency_key: str,
) -> SavedPolicy:
    """CAS-update only inert policy data in the caller's transaction.

    This method deliberately has no parameter for either activation switch.
    Authorization and commit belong to the eventual service boundary.
    """
    if (
        type(expected_revision) is not int
        or expected_revision < 1
        or any(
            not value or value != value.strip() or len(value) > 200
            for value in (actor_ref, request_id, idempotency_key)
        )
    ):
        raise ContractError("INVALID_SETTINGS_COMMAND")
    quota_doc = quotas.model_dump(mode="json")
    retention_doc = retention.model_dump(mode="json")
    request_hash = config_hash({"quotas": quota_doc, "retention": retention_doc})
    receipt = {
        "actor": actor_ref,
        "operation": "save_disabled_policy",
        "resource": "global",
        "key": idempotency_key,
    }

    def replay() -> SavedPolicy | None:
        row = session.execute(
            text("""
                SELECT request_hash, response_ref, state
                FROM automation_command_receipts
                WHERE actor_ref = :actor AND operation = :operation
                  AND resource_key = :resource AND idempotency_key = :key
            """),
            receipt,
        ).one_or_none()
        if row is None:
            return None
        if row.request_hash != request_hash:
            raise ContractError("IDEMPOTENCY_KEY_CONFLICT")
        if row.state != "COMPLETED" or not row.response_ref:
            raise ContractError("COMMAND_NOT_COMPLETED")
        version, revision = (int(part) for part in row.response_ref.split(":"))
        return SavedPolicy(revision, version, replayed=True)

    previous = replay()
    if previous is not None:
        return previous
    row = session.execute(
        text("""
            SELECT id, revision, policy_version
            FROM automation_settings WHERE singleton_key = 'global'
              AND runtime_enabled = false AND global_outbound_enabled = false
            FOR UPDATE
        """)
    ).one_or_none()
    if row is None:
        raise ContractError("SETTINGS_NOT_DISABLED")
    if row.revision != expected_revision:
        previous = replay()
        if previous is not None:
            return previous
        raise ContractError("SETTINGS_REVISION_CONFLICT")
    updated = session.execute(
        text("""
            UPDATE automation_settings
            SET quotas = CAST(:quotas AS jsonb),
                retention_policy = CAST(:retention AS jsonb),
                policy_version = policy_version + 1,
                revision = revision + 1,
                updated_by = :actor, updated_at = now()
            WHERE id = :id AND revision = :expected_revision
              AND runtime_enabled = false AND global_outbound_enabled = false
            RETURNING revision, policy_version
        """),
        {
            "id": row.id,
            "expected_revision": expected_revision,
            "quotas": json.dumps(quota_doc, separators=(",", ":")),
            "retention": json.dumps(retention_doc, separators=(",", ":")),
            "actor": actor_ref,
        },
    ).one_or_none()
    if updated is None:
        raise ContractError("SETTINGS_REVISION_CONFLICT")
    session.execute(
        text("""
            INSERT INTO automation_audit_events (
                id, actor_ref, actor_kind, operation, resource_type, resource_id,
                before_version, after_version, request_id, outcome, redacted_details
            ) VALUES (
                :id, :actor, 'user', 'save_disabled_policy', 'settings', :resource_id,
                :before_version, :after_version, :request_id, 'succeeded', '{}'::jsonb
            )
        """),
        {
            "id": uuid4(),
            "actor": actor_ref,
            "resource_id": str(row.id),
            "before_version": str(row.policy_version),
            "after_version": str(updated.policy_version),
            "request_id": request_id,
        },
    )
    session.execute(
        text("""
            INSERT INTO automation_command_receipts (
                id, actor_ref, operation, resource_key, idempotency_key,
                request_hash, response_ref, state
            ) VALUES (
                :id, :actor, :operation, :resource, :key,
                :request_hash, :response_ref, 'COMPLETED'
            )
        """),
        {
            **receipt,
            "id": uuid4(),
            "request_hash": request_hash,
            "response_ref": f"{updated.policy_version}:{updated.revision}",
        },
    )
    return SavedPolicy(updated.revision, updated.policy_version)
