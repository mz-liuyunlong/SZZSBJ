"""Transactional quota reservation; no provider calls or delivery decisions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError

_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


@dataclass(frozen=True, slots=True)
class QuotaBucket:
    scope_key: str
    bucket_key: str
    window_start: datetime
    window_end: datetime
    limit: int


def _validate_bucket(bucket: QuotaBucket) -> None:
    if (
        not isinstance(bucket, QuotaBucket)
        or any(
            not isinstance(value, str) or not _KEY.fullmatch(value)
            for value in (bucket.scope_key, bucket.bucket_key)
        )
        or not isinstance(bucket.window_start, datetime)
        or bucket.window_start.tzinfo is None
        or not isinstance(bucket.window_end, datetime)
        or bucket.window_end.tzinfo is None
        or bucket.window_end <= bucket.window_start
        or type(bucket.limit) is not int
        or not 1 <= bucket.limit <= 1_000_000
    ):
        raise ContractError("INVALID_QUOTA_BUCKET")


def reserve_action_quota(
    session: Session,
    *,
    action_id: UUID,
    attempt_no: int,
    bucket: QuotaBucket,
    quantity: int = 1,
) -> str:
    """Reserve within an explicit approved cap, atomically and idempotently.

    The service must validate the cap against the current policy and reserve
    every required bucket in one surrounding transaction before any send.
    """
    _validate_bucket(bucket)
    if (
        not isinstance(action_id, UUID)
        or type(attempt_no) is not int
        or attempt_no < 1
        or type(quantity) is not int
        or not 1 <= quantity <= bucket.limit
    ):
        raise ContractError("INVALID_QUOTA_RESERVATION")
    # Hold the switches through the caller transaction so a concurrent disable
    # cannot commit between the check and reservation.
    enabled = session.scalar(
        text("""
            SELECT 1 FROM automation_settings
            WHERE singleton_key = 'global'
              AND runtime_enabled = true AND global_outbound_enabled = true
            FOR SHARE
        """)
    )
    if enabled != 1:
        raise ContractError("AUTOMATION_OUTBOUND_DISABLED")
    params = {
        "action_id": action_id,
        "attempt_no": attempt_no,
        "scope_key": bucket.scope_key,
        "bucket_key": bucket.bucket_key,
        "window_start": bucket.window_start,
        "window_end": bucket.window_end,
        "limit": bucket.limit,
        "quantity": quantity,
    }
    action_exists = session.scalar(
        text("""
            SELECT 1 FROM automation_actions AS action
            JOIN automation_rule_versions AS version
              ON version.id = action.rule_version_id
            JOIN automation_rules AS rule ON rule.id = version.rule_id
            WHERE action.id = :action_id AND action.scope_key = :scope_key
              AND action.status IN ('PENDING', 'RETRY_WAIT')
              AND rule.status = 'active'
              AND rule.published_version_id = action.rule_version_id
              AND rule.activation_epoch = action.epoch
            FOR UPDATE OF action, rule
        """),
        params,
    )
    if action_exists != 1:
        raise ContractError("QUOTA_ACTION_NOT_ELIGIBLE")
    session.execute(
        text("""
            INSERT INTO automation_rate_buckets (
                scope_key, bucket_key, window_start, window_end
            ) VALUES (:scope_key, :bucket_key, :window_start, :window_end)
            ON CONFLICT (scope_key, bucket_key, window_start) DO NOTHING
        """),
        params,
    )
    row = session.execute(
        text("""
            SELECT window_end, reserved_count, accepted_count
            FROM automation_rate_buckets
            WHERE scope_key = :scope_key AND bucket_key = :bucket_key
              AND window_start = :window_start
            FOR UPDATE
        """),
        params,
    ).one()
    if row.window_end != bucket.window_end:
        raise ContractError("QUOTA_WINDOW_CONFLICT")
    previous = session.execute(
        text("""
            SELECT quantity, state FROM automation_rate_reservations
            WHERE action_id = :action_id AND attempt_no = :attempt_no
              AND scope_key = :scope_key AND bucket_key = :bucket_key
              AND window_start = :window_start
        """),
        params,
    ).one_or_none()
    if previous is not None:
        if previous.quantity != quantity:
            raise ContractError("QUOTA_RESERVATION_CONFLICT")
        return str(previous.state)
    if row.reserved_count + row.accepted_count + quantity > bucket.limit:
        raise ContractError("QUOTA_LIMIT_REACHED")
    session.execute(
        text("""
            INSERT INTO automation_rate_reservations (
                id, action_id, attempt_no, scope_key, bucket_key,
                window_start, quantity, state
            ) VALUES (
                :id, :action_id, :attempt_no, :scope_key, :bucket_key,
                :window_start, :quantity, 'RESERVED'
            )
        """),
        {**params, "id": uuid4()},
    )
    session.execute(
        text("""
            UPDATE automation_rate_buckets
            SET reserved_count = reserved_count + :quantity,
                revision = revision + 1
            WHERE scope_key = :scope_key AND bucket_key = :bucket_key
              AND window_start = :window_start
        """),
        params,
    )
    return "RESERVED"


def reserve_action_quotas(
    session: Session,
    *,
    action_id: UUID,
    attempt_no: int,
    buckets: tuple[QuotaBucket, ...],
    quantity: int = 1,
) -> None:
    """Reserve every required layer or none, in stable lock order."""
    if not isinstance(buckets, tuple) or not 1 <= len(buckets) <= 8:
        raise ContractError("INVALID_QUOTA_LAYERS")
    for bucket in buckets:
        _validate_bucket(bucket)
    ordered = sorted(
        buckets,
        key=lambda item: (item.scope_key, item.bucket_key, item.window_start),
    )
    identities = [(item.scope_key, item.bucket_key, item.window_start) for item in ordered]
    if len(set(identities)) != len(identities):
        raise ContractError("DUPLICATE_QUOTA_BUCKET")
    with session.begin_nested():
        for bucket in ordered:
            state = reserve_action_quota(
                session,
                action_id=action_id,
                attempt_no=attempt_no,
                bucket=bucket,
                quantity=quantity,
            )
            if state != "RESERVED":
                raise ContractError("QUOTA_RESERVATION_NOT_ACTIVE")


def settle_action_quota(
    session: Session,
    *,
    action_id: UUID,
    attempt_no: int,
    bucket: QuotaBucket,
    outcome: str,
) -> None:
    """Consume, explicitly release, or conservatively retain an unknown send."""
    _validate_bucket(bucket)
    if (
        not isinstance(action_id, UUID)
        or type(attempt_no) is not int
        or attempt_no < 1
        or outcome not in {"CONSUMED", "RELEASED", "UNKNOWN"}
    ):
        raise ContractError("INVALID_QUOTA_SETTLEMENT")
    params = {
        "action_id": action_id,
        "attempt_no": attempt_no,
        "scope_key": bucket.scope_key,
        "bucket_key": bucket.bucket_key,
        "window_start": bucket.window_start,
    }
    # Lock the bucket first, matching reservation lock order under contention.
    bucket_exists = session.scalar(
        text("""
            SELECT 1 FROM automation_rate_buckets
            WHERE scope_key = :scope_key AND bucket_key = :bucket_key
              AND window_start = :window_start FOR UPDATE
        """),
        params,
    )
    if bucket_exists is None:
        raise ContractError("QUOTA_RESERVATION_NOT_FOUND")
    reservation = session.execute(
        text("""
            SELECT id, quantity, state FROM automation_rate_reservations
            WHERE action_id = :action_id AND attempt_no = :attempt_no
              AND scope_key = :scope_key AND bucket_key = :bucket_key
              AND window_start = :window_start FOR UPDATE
        """),
        params,
    ).one_or_none()
    if reservation is None:
        raise ContractError("QUOTA_RESERVATION_NOT_FOUND")
    if reservation.state == outcome:
        return
    if reservation.state not in {"RESERVED", "UNKNOWN"} or (
        reservation.state == "UNKNOWN" and outcome != "CONSUMED"
    ):
        raise ContractError("QUOTA_SETTLEMENT_CONFLICT")
    reserved_delta = -reservation.quantity if outcome in {"CONSUMED", "RELEASED"} else 0
    accepted_delta = reservation.quantity if outcome == "CONSUMED" else 0
    session.execute(
        text("""
            UPDATE automation_rate_reservations
            SET state = :outcome, finalized_at = now()
            WHERE id = :id
        """),
        {"id": reservation.id, "outcome": outcome},
    )
    session.execute(
        text("""
            UPDATE automation_rate_buckets
            SET reserved_count = reserved_count + :reserved_delta,
                accepted_count = accepted_count + :accepted_delta,
                revision = revision + 1
            WHERE scope_key = :scope_key AND bucket_key = :bucket_key
              AND window_start = :window_start
        """),
        {
            **params,
            "reserved_delta": reserved_delta,
            "accepted_delta": accepted_delta,
        },
    )
