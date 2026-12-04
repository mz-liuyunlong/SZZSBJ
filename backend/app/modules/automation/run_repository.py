"""Fenced run leases for the disabled-by-default automation runtime."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.settings_repository import read_runtime_switches

SAFE_ERROR_CODE_PATTERN = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
SAFE_RUN_KEY_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


@dataclass(frozen=True, slots=True)
class RunLease:
    run_id: UUID
    token: UUID
    fence: int


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_id: UUID
    status: str
    created_at: datetime
    due_at: datetime
    finished_at: datetime | None
    error_code: str | None


@dataclass(frozen=True, slots=True)
class RunPage:
    items: tuple[RunSummary, ...]
    next_cursor: tuple[datetime, UUID] | None


@dataclass(frozen=True, slots=True)
class PreviewSummary:
    item_id: UUID
    result: str
    reason_codes: tuple[str, ...]
    as_of: datetime


@dataclass(frozen=True, slots=True)
class PreviewPage:
    items: tuple[PreviewSummary, ...]
    next_cursor: UUID | None


def list_preview_summaries(
    session: Session,
    *,
    rule_id: UUID,
    run_id: UUID,
    allowed_scope_keys: frozenset[str],
    limit: int = 50,
    after_id: UUID | None = None,
) -> PreviewPage:
    """Page only authorized-scope preview summaries without object or payload fields.

    The service layer must derive allowed_scope_keys from current IAM rights;
    callers must not accept this set directly from an HTTP request.
    """
    if (
        not isinstance(rule_id, UUID)
        or not isinstance(run_id, UUID)
        or type(limit) is not int
        or not 1 <= limit <= 100
        or not isinstance(allowed_scope_keys, frozenset)
        or not 1 <= len(allowed_scope_keys) <= 100
        or any(
            not isinstance(key, str) or not key or key != key.strip() or len(key) > 200
            for key in allowed_scope_keys
        )
        or (after_id is not None and not isinstance(after_id, UUID))
    ):
        raise ContractError("INVALID_PREVIEW_PAGE")
    rows = session.execute(
        text("""
            SELECT item.id, item.result, item.reason_codes, item.as_of
            FROM automation_preview_items AS item
            JOIN automation_runs AS run ON run.id = item.run_id
            JOIN automation_rule_versions AS version ON version.id = run.rule_version_id
            WHERE version.rule_id = :rule_id AND run.id = :run_id
              AND item.scope_key = ANY(:scope_keys)
              AND (CAST(:after_id AS uuid) IS NULL OR item.id > CAST(:after_id AS uuid))
            ORDER BY item.id
            LIMIT :limit
        """),
        {
            "rule_id": rule_id,
            "run_id": run_id,
            "scope_keys": list(allowed_scope_keys),
            "after_id": after_id,
            "limit": limit + 1,
        },
    ).all()
    page = rows[:limit]
    summaries: list[PreviewSummary] = []
    for row in page:
        reasons = row.reason_codes
        if (
            not isinstance(reasons, list)
            or any(
                not isinstance(value, str) or not SAFE_ERROR_CODE_PATTERN.fullmatch(value)
                for value in reasons
            )
            or not SAFE_ERROR_CODE_PATTERN.fullmatch(row.result)
        ):
            raise ContractError("UNSAFE_PREVIEW_RESULT")
        summaries.append(PreviewSummary(row.id, row.result, tuple(reasons), row.as_of))
    cursor = summaries[-1].item_id if len(rows) > limit else None
    return PreviewPage(tuple(summaries), cursor)


def enqueue_evaluation_run(
    session: Session,
    *,
    rule_version_id: UUID,
    epoch: int,
    trigger_key: str,
    trigger_identity: str,
    shard_key: str,
    as_of: datetime,
    due_at: datetime,
    auth_snapshot: dict[str, object],
) -> UUID | None:
    """Idempotently queue one exact active rule version in the caller transaction.

    Closed runtime, stale versions and stale epochs create no rows. An identity
    collision with different inputs fails rather than silently reusing a run.
    """
    if (
        not isinstance(rule_version_id, UUID)
        or type(epoch) is not int
        or epoch < 0
        or any(
            not isinstance(key, str) or not SAFE_RUN_KEY_PATTERN.fullmatch(key)
            for key in (trigger_key, trigger_identity, shard_key)
        )
        or not isinstance(as_of, datetime)
        or as_of.tzinfo is None
        or not isinstance(due_at, datetime)
        or due_at.tzinfo is None
        or not isinstance(auth_snapshot, dict)
    ):
        raise ContractError("INVALID_RUN_COMMAND")
    try:
        snapshot_json = json.dumps(
            auth_snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise ContractError("INVALID_RUN_COMMAND") from exc
    if len(snapshot_json) > 65_536:
        raise ContractError("INVALID_RUN_COMMAND")
    if not read_runtime_switches(session).runtime_enabled:
        return None
    identity = {
        "version_id": rule_version_id,
        "epoch": epoch,
        "trigger_key": trigger_key,
        "trigger_identity": trigger_identity,
        "shard_key": shard_key,
    }
    row = session.execute(
        text("""
            INSERT INTO automation_runs (
                id, rule_version_id, epoch, trigger_key, run_kind,
                trigger_identity, shard_key, status, as_of, due_at, auth_snapshot
            )
            SELECT :id, version.id, :epoch, :trigger_key, 'evaluation',
                   :trigger_identity, :shard_key, 'PENDING', :as_of, :due_at,
                   CAST(:auth_snapshot AS jsonb)
            FROM automation_rule_versions AS version
            JOIN automation_rules AS rule ON rule.id = version.rule_id
            WHERE version.id = :version_id
              AND rule.published_version_id = version.id
              AND rule.activation_epoch = :epoch
              AND rule.status = 'active'
              AND EXISTS (
                  SELECT 1 FROM automation_settings
                  WHERE singleton_key = 'global' AND runtime_enabled = true
              )
            ON CONFLICT (
                rule_version_id, epoch, trigger_key, trigger_identity, shard_key, run_kind
            ) DO NOTHING
            RETURNING id
        """),
        {
            **identity,
            "id": uuid4(),
            "as_of": as_of,
            "due_at": due_at,
            "auth_snapshot": snapshot_json,
        },
    ).scalar_one_or_none()
    if row is not None:
        return row
    existing = session.execute(
        text("""
            SELECT run.id, run.as_of, run.due_at, run.auth_snapshot
            FROM automation_runs AS run
            JOIN automation_rule_versions AS version ON version.id = run.rule_version_id
            JOIN automation_rules AS rule ON rule.id = version.rule_id
            WHERE run.rule_version_id = :version_id AND run.epoch = :epoch
              AND run.trigger_key = :trigger_key
              AND run.trigger_identity = :trigger_identity
              AND run.shard_key = :shard_key AND run.run_kind = 'evaluation'
              AND rule.status = 'active'
              AND rule.published_version_id = version.id
              AND rule.activation_epoch = run.epoch
        """),
        identity,
    ).one_or_none()
    if existing is None:
        return None
    if (
        existing.as_of != as_of
        or existing.due_at != due_at
        or existing.auth_snapshot != auth_snapshot
    ):
        raise ContractError("RUN_IDENTITY_CONFLICT")
    return existing.id


def list_rule_runs(
    session: Session,
    *,
    rule_id: UUID,
    limit: int = 50,
    before: tuple[datetime, UUID] | None = None,
) -> RunPage:
    """Read a bounded rule history page after the caller has checked IAM scope.

    Never load auth snapshots, payloads, object keys or other business detail.
    """
    if not isinstance(rule_id, UUID) or type(limit) is not int or not 1 <= limit <= 100:
        raise ContractError("INVALID_RUN_PAGE")
    if before is not None and (
        not isinstance(before, tuple)
        or len(before) != 2
        or not isinstance(before[0], datetime)
        or before[0].tzinfo is None
        or not isinstance(before[1], UUID)
    ):
        raise ContractError("INVALID_RUN_CURSOR")
    cursor_predicate = "AND (run.created_at, run.id) < (:before_at, :before_id)" if before else ""
    rows = session.execute(
        text(f"""
            SELECT run.id, run.status, run.created_at, run.due_at,
                   run.finished_at, run.error_code
            FROM automation_runs AS run
            JOIN automation_rule_versions AS version ON version.id = run.rule_version_id
            WHERE version.rule_id = :rule_id
              {cursor_predicate}
            ORDER BY run.created_at DESC, run.id DESC
            LIMIT :limit
        """),
        {
            "rule_id": rule_id,
            "limit": limit + 1,
            **({"before_at": before[0], "before_id": before[1]} if before else {}),
        },
    ).all()
    page = rows[:limit]
    items_list = []
    for row in page:
        if row.error_code is not None and not SAFE_ERROR_CODE_PATTERN.fullmatch(row.error_code):
            raise ContractError("UNSAFE_RUN_ERROR_CODE")
        items_list.append(
            RunSummary(
                row.id, row.status, row.created_at, row.due_at, row.finished_at, row.error_code
            )
        )
    items = tuple(items_list)
    cursor = (items[-1].created_at, items[-1].run_id) if len(rows) > limit else None
    return RunPage(items, cursor)


def claim_due_run(session: Session, *, lease_seconds: int = 60) -> RunLease | None:
    """Claim one due run; concurrent claimers skip locked rows.

    A run is eligible only while its exact version and activation epoch are
    still published. The caller owns the surrounding transaction.
    """
    if not 1 <= lease_seconds <= 300:
        raise ContractError("INVALID_RUN_LEASE")
    if not read_runtime_switches(session).runtime_enabled:
        return None
    row = session.execute(
        text("""
            SELECT run.id
            FROM automation_runs AS run
            JOIN automation_rule_versions AS version ON version.id = run.rule_version_id
            JOIN automation_rules AS rule ON rule.id = version.rule_id
            WHERE rule.status = 'active'
              AND rule.published_version_id = run.rule_version_id
              AND rule.activation_epoch = run.epoch
              AND run.due_at <= now()
              AND (run.next_retry_at IS NULL OR run.next_retry_at <= now())
              AND (
                  run.status = 'PENDING'
                  OR (run.status IN ('LEASED', 'RUNNING') AND run.lease_until < now())
              )
            ORDER BY run.due_at, run.created_at, run.id
            FOR UPDATE OF run SKIP LOCKED
            LIMIT 1
        """)
    ).one_or_none()
    if row is None:
        return None
    token = uuid4()
    result = session.execute(
        text("""
            UPDATE automation_runs
            SET status = 'LEASED', lease_token = :token,
                lease_until = now() + make_interval(secs => :seconds),
                fence = fence + 1, started_at = COALESCE(started_at, now())
            WHERE id = :id
              AND EXISTS (
                  SELECT 1 FROM automation_settings
                  WHERE singleton_key = 'global' AND runtime_enabled = true
              )
              AND EXISTS (
                  SELECT 1 FROM automation_rule_versions AS version
                  JOIN automation_rules AS rule ON rule.id = version.rule_id
                  WHERE version.id = automation_runs.rule_version_id
                    AND rule.status = 'active'
                    AND rule.published_version_id = automation_runs.rule_version_id
                    AND rule.activation_epoch = automation_runs.epoch
              )
            RETURNING fence
        """),
        {"token": token, "seconds": lease_seconds, "id": row.id},
    ).scalar_one_or_none()
    return RunLease(row.id, token, int(result)) if result is not None else None


def finish_claimed_run(
    session: Session,
    *,
    lease: RunLease,
    status: str,
    error_code: str | None = None,
) -> None:
    """Finish only the live lease. Stale workers cannot overwrite a reclaimed run."""
    if (
        status not in {"SUCCEEDED", "FAILED", "BLOCKED"}
        or (status == "SUCCEEDED" and error_code is not None)
        or (status != "SUCCEEDED" and not error_code)
    ):
        raise ContractError("INVALID_RUN_RESULT")
    if error_code is not None and not SAFE_ERROR_CODE_PATTERN.fullmatch(error_code):
        raise ContractError("INVALID_RUN_ERROR_CODE")
    result = session.execute(
        text("""
            UPDATE automation_runs
            SET status = :status, error_code = :error_code,
                lease_token = NULL, lease_until = NULL, finished_at = now()
            WHERE id = :id AND lease_token = :token AND fence = :fence
              AND lease_until > now() AND status IN ('LEASED', 'RUNNING')
              AND EXISTS (
                  SELECT 1 FROM automation_settings
                  WHERE singleton_key = 'global' AND runtime_enabled = true
              )
              AND EXISTS (
                  SELECT 1 FROM automation_rule_versions AS version
                  JOIN automation_rules AS rule ON rule.id = version.rule_id
                  WHERE version.id = automation_runs.rule_version_id
                    AND rule.status = 'active'
                    AND rule.published_version_id = automation_runs.rule_version_id
                    AND rule.activation_epoch = automation_runs.epoch
              )
        """),
        {
            "status": status,
            "error_code": error_code,
            "id": lease.run_id,
            "token": lease.token,
            "fence": lease.fence,
        },
    )
    if result.rowcount != 1:
        raise ContractError("RUN_LEASE_LOST")
