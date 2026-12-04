"""Transaction-scoped rule drafts; this module never publishes or runs a rule."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError, canonical_json, config_hash
from app.modules.automation.rule_spec import parse_rule


@dataclass(frozen=True, slots=True)
class SavedDraft:
    version_id: UUID
    version: int
    rule_revision: int
    replayed: bool = False


def create_disabled_rule(
    session: Session,
    *,
    rule_key: str,
    name: str,
    owner_ref: str,
    actor_ref: str,
    request_id: str,
    idempotency_key: str,
) -> UUID:
    """Create only a disabled rule shell with an atomic audit and receipt.

    Rule names and owner references are never placed in audit details. The
    caller must enforce its existing IAM scope and transaction boundary.
    """
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,127}", rule_key) or not 2 <= len(name) <= 120:
        raise ContractError("INVALID_RULE_IDENTITY")
    if any(
        not value or value != value.strip() or len(value) > 200
        for value in (owner_ref, actor_ref, request_id, idempotency_key)
    ):
        raise ContractError("INVALID_DRAFT_COMMAND")
    request_hash = config_hash({"rule_key": rule_key, "name": name, "owner_ref": owner_ref})
    receipt_params = {
        "actor": actor_ref,
        "operation": "create_disabled_rule",
        "resource": rule_key,
        "key": idempotency_key,
    }

    def replay() -> UUID | None:
        receipt = session.execute(
            text("""
                SELECT request_hash, response_ref, state
                FROM automation_command_receipts
                WHERE actor_ref = :actor AND operation = :operation
                  AND resource_key = :resource AND idempotency_key = :key
            """),
            receipt_params,
        ).one_or_none()
        if receipt is None:
            return None
        if receipt.request_hash != request_hash:
            raise ContractError("IDEMPOTENCY_KEY_CONFLICT")
        if receipt.state != "COMPLETED" or not receipt.response_ref:
            raise ContractError("COMMAND_NOT_COMPLETED")
        return UUID(receipt.response_ref)

    existing = replay()
    if existing is not None:
        return existing
    rule_id = uuid4()
    inserted = session.execute(
        text("""
            INSERT INTO automation_rules (
                id, rule_key, name, owner_ref, status, created_by, updated_by
            ) VALUES (
                :id, :key, :name, :owner, 'disabled', :actor, :actor
            ) ON CONFLICT (rule_key) DO NOTHING RETURNING id
        """),
        {"id": rule_id, "key": rule_key, "name": name, "owner": owner_ref, "actor": actor_ref},
    ).scalar_one_or_none()
    if inserted is None:
        existing = replay()
        if existing is not None:
            return existing
        raise ContractError("RULE_KEY_EXISTS")
    session.execute(
        text("""
            INSERT INTO automation_audit_events (
                id, actor_ref, actor_kind, operation, resource_type, resource_id,
                request_id, outcome, redacted_details
            ) VALUES (
                :id, :actor, 'user', 'create_disabled_rule', 'rule', :rule_id,
                :request_id, 'succeeded', '{}'::jsonb
            )
        """),
        {"id": uuid4(), "actor": actor_ref, "rule_id": str(rule_id), "request_id": request_id},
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
            **receipt_params,
            "id": uuid4(),
            "request_hash": request_hash,
            "response_ref": str(rule_id),
        },
    )
    return rule_id


def save_rule_draft(
    session: Session,
    *,
    rule_id: UUID,
    expected_revision: int,
    definition: JsonValue,
    dependency_lock: JsonValue,
    scope_snapshot: JsonValue,
    actor_ref: str,
    request_id: str,
    idempotency_key: str,
) -> SavedDraft:
    """Append a version, move the draft pointer, and audit in the caller's transaction.

    The caller must supply authorization and a validated dependency lock. This
    storage primitive deliberately has no publish/activate/outbound operation.
    On any exception the caller must roll back the whole transaction.
    """
    if expected_revision < 1 or any(
        not value or value != value.strip() or len(value) > 200
        for value in (actor_ref, request_id, idempotency_key)
    ):
        raise ContractError("INVALID_DRAFT_COMMAND")
    parsed = parse_rule(definition)
    normalized = parsed.model_dump(mode="json", exclude_none=True)
    definition_json = canonical_json(normalized).decode("utf-8")
    lock_json = canonical_json(dependency_lock).decode("utf-8")
    scope_json = canonical_json(scope_snapshot).decode("utf-8")
    request_hash = config_hash(
        {
            "rule_id": str(rule_id),
            "expected_revision": expected_revision,
            "definition_hash": config_hash(normalized),
            "dependency_hash": config_hash(dependency_lock),
            "scope_hash": config_hash(scope_snapshot),
        }
    )
    rule = session.execute(
        text("""
            SELECT revision, status, draft_version_id
            FROM automation_rules WHERE id = :rule_id FOR UPDATE
        """),
        {"rule_id": rule_id},
    ).one_or_none()
    if rule is None:
        raise ContractError("RULE_NOT_FOUND")
    receipt_params = {
        "actor": actor_ref,
        "operation": "save_rule_draft",
        "resource": str(rule_id),
        "key": idempotency_key,
    }
    receipt = session.execute(
        text("""
            SELECT request_hash, response_ref, state
            FROM automation_command_receipts
            WHERE actor_ref = :actor AND operation = :operation
              AND resource_key = :resource AND idempotency_key = :key
        """),
        receipt_params,
    ).one_or_none()
    if receipt is not None:
        if receipt.request_hash != request_hash:
            raise ContractError("IDEMPOTENCY_KEY_CONFLICT")
        if receipt.state != "COMPLETED" or not receipt.response_ref:
            raise ContractError("COMMAND_NOT_COMPLETED")
        version_id, version, revision = receipt.response_ref.split(":")
        return SavedDraft(UUID(version_id), int(version), int(revision), replayed=True)
    if rule.status not in ("disabled", "draft"):
        raise ContractError("RULE_NOT_EDITABLE")
    if rule.revision != expected_revision:
        raise ContractError("RULE_REVISION_CONFLICT")
    version = int(
        session.execute(
            text("""
                SELECT COALESCE(MAX(version), 0) + 1
                FROM automation_rule_versions WHERE rule_id = :id
            """),
            {"id": rule_id},
        ).scalar_one()
    )
    version_id = uuid4()
    session.execute(
        text("""
            INSERT INTO automation_rule_versions (
                id, rule_id, version, definition, dependency_lock, scope_snapshot,
                config_hash, schema_version, validation_result
            ) VALUES (
                :id, :rule_id, :version, CAST(:definition AS jsonb),
                CAST(:dependency_lock AS jsonb), CAST(:scope_snapshot AS jsonb),
                :config_hash, :schema_version, '{}'::jsonb
            )
        """),
        {
            "id": version_id,
            "rule_id": rule_id,
            "version": version,
            "definition": definition_json,
            "dependency_lock": lock_json,
            "scope_snapshot": scope_json,
            "config_hash": config_hash(normalized),
            "schema_version": parsed.schema_version,
        },
    )
    new_revision = expected_revision + 1
    session.execute(
        text("""
            UPDATE automation_rules
            SET draft_version_id = :version_id, revision = :new_revision,
                status = 'draft', updated_by = :actor, updated_at = now()
            WHERE id = :rule_id AND revision = :expected_revision
        """),
        {
            "version_id": version_id,
            "new_revision": new_revision,
            "actor": actor_ref,
            "rule_id": rule_id,
            "expected_revision": expected_revision,
        },
    )
    session.execute(
        text("""
            INSERT INTO automation_audit_events (
                id, actor_ref, actor_kind, operation, resource_type, resource_id,
                before_version, after_version, request_id, outcome, redacted_details
            ) VALUES (
                :id, :actor, 'user', 'save_rule_draft', 'rule', :rule_id,
                :before_version, :after_version, :request_id, 'succeeded', '{}'::jsonb
            )
        """),
        {
            "id": uuid4(),
            "actor": actor_ref,
            "rule_id": str(rule_id),
            "before_version": str(version - 1) if version > 1 else None,
            "after_version": str(version),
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
            **receipt_params,
            "id": uuid4(),
            "request_hash": request_hash,
            "response_ref": f"{version_id}:{version}:{new_revision}",
        },
    )
    return SavedDraft(version_id, version, new_revision)


def copy_historical_rule_to_draft(
    session: Session,
    *,
    rule_id: UUID,
    source_version_id: UUID,
    expected_revision: int,
    dependency_lock: JsonValue,
    scope_snapshot: JsonValue,
    actor_ref: str,
    request_id: str,
    idempotency_key: str,
) -> SavedDraft:
    """Append a new draft from a historical definition; never revive old grants.

    The service must revalidate and supply a fresh dependency lock and scope
    snapshot. Authorization and transaction ownership remain with that service.
    """
    if not isinstance(rule_id, UUID) or not isinstance(source_version_id, UUID):
        raise ContractError("INVALID_DRAFT_COMMAND")
    definition = session.execute(
        text("""
            SELECT definition FROM automation_rule_versions
            WHERE id = :version_id AND rule_id = :rule_id
        """),
        {"version_id": source_version_id, "rule_id": rule_id},
    ).scalar_one_or_none()
    if definition is None:
        raise ContractError("RULE_VERSION_NOT_FOUND")
    return save_rule_draft(
        session,
        rule_id=rule_id,
        expected_revision=expected_revision,
        definition=definition,
        dependency_lock=dependency_lock,
        scope_snapshot=scope_snapshot,
        actor_ref=actor_ref,
        request_id=request_id,
        idempotency_key=idempotency_key,
    )
