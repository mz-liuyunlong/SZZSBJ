"""Fenced run leases for the disabled-by-default automation runtime."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.settings_repository import read_runtime_switches


@dataclass(frozen=True, slots=True)
class RunLease:
    run_id: UUID
    token: UUID
    fence: int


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
    if error_code is not None and not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", error_code):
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
