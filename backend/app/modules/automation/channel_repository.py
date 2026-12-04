"""Transaction-scoped channel revocation; no activation or external sends."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError, config_hash


@dataclass(frozen=True, slots=True)
class DisabledChannel:
    revision: int
    replayed: bool = False


def disable_channel(
    session: Session,
    *,
    channel_id: UUID,
    expected_revision: int,
    actor_ref: str,
    request_id: str,
    idempotency_key: str,
) -> DisabledChannel:
    """Disable one channel with CAS, audit and receipt in the caller's transaction."""
    if (
        not isinstance(channel_id, UUID)
        or type(expected_revision) is not int
        or expected_revision < 1
        or any(
            not value or value != value.strip() or len(value) > 200
            for value in (actor_ref, request_id, idempotency_key)
        )
    ):
        raise ContractError("INVALID_CHANNEL_COMMAND")
    receipt = {
        "actor": actor_ref,
        "operation": "disable_channel",
        "resource": str(channel_id),
        "key": idempotency_key,
    }
    request_hash = config_hash(
        {"channel_id": str(channel_id), "expected_revision": expected_revision}
    )

    def replay() -> DisabledChannel | None:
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
        return DisabledChannel(int(row.response_ref), replayed=True)

    previous = replay()
    if previous is not None:
        return previous
    channel = session.execute(
        text("""
            SELECT id, revision, enabled FROM automation_channels
            WHERE id = :id FOR UPDATE
        """),
        {"id": channel_id},
    ).one_or_none()
    if channel is None:
        raise ContractError("CHANNEL_NOT_FOUND")
    if channel.revision != expected_revision:
        previous = replay()
        if previous is not None:
            return previous
        raise ContractError("CHANNEL_REVISION_CONFLICT")
    if not channel.enabled:
        raise ContractError("CHANNEL_ALREADY_DISABLED")
    new_revision = session.execute(
        text("""
            UPDATE automation_channels
            SET enabled = false, revision = revision + 1,
                updated_by = :actor, updated_at = now()
            WHERE id = :id AND revision = :revision AND enabled = true
            RETURNING revision
        """),
        {"id": channel_id, "revision": expected_revision, "actor": actor_ref},
    ).scalar_one_or_none()
    if new_revision is None:
        raise ContractError("CHANNEL_REVISION_CONFLICT")
    session.execute(
        text("""
            INSERT INTO automation_audit_events (
                id, actor_ref, actor_kind, operation, resource_type,
                resource_id, before_version, after_version, request_id,
                outcome, redacted_details
            ) VALUES (
                :id, :actor, 'user', 'disable_channel', 'channel',
                :resource, :before, :after, :request_id,
                'succeeded', '{}'::jsonb
            )
        """),
        {
            "id": uuid4(),
            "actor": actor_ref,
            "resource": str(channel_id),
            "before": str(expected_revision),
            "after": str(new_revision),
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
            "response_ref": str(new_revision),
        },
    )
    return DisabledChannel(new_revision)
