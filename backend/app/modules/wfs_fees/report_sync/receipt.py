"""Bind report creation and verified provider read-back to one durable business key."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.walmart_scf.persistence import DbWriteLedger, WalmartWriteLedgerEntry
from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from app.modules.wfs_fees.report_sync.store_route import GATEWAY_ACTOR
from app.modules.wfs_fees.report_sync.walmart import RemoteFailure


def timed_out(job: WalmartWfsReportJob) -> list[dict]:
    return [w for w in job.warnings or [] if isinstance(w, dict) and w.get("expired_request")]


def reference(job: WalmartWfsReportJob) -> str:
    # Only a confirmed timeout opens a new write identity. Transport retries keep it.
    expired = timed_out(job)
    suffix = f":retry{len(expired)}" if expired else ""
    return (
        f"wfs:report:{job.store_code}:{job.report_type}:"
        f"{job.period_start}:{job.period_end}:{job.id}{suffix}"
    )


def ledger_status(session: Session, job: WalmartWfsReportJob) -> str | None:
    return session.scalar(
        select(WalmartWriteLedgerEntry.outcome).where(
            WalmartWriteLedgerEntry.idempotency_key == job.submission_ref,
            WalmartWriteLedgerEntry.store_code == job.store_code,
            WalmartWriteLedgerEntry.actor_uid == GATEWAY_ACTOR,
            WalmartWriteLedgerEntry.operation_key == "report_request_create",
        )
    )


def settlement_digest(job: WalmartWfsReportJob) -> str:
    from app.modules.wfs_fees.report_sync.steps import _range_body

    prepared = reviewed_registry().prepare(
        "report_request_create",
        params={"reportType": job.report_type, "reportVersion": "v1"},
        body=_range_body(job),
    )
    return sha256_hex(
        {
            "method": prepared.method,
            "path": prepared.path,
            "params": dict(prepared.params or {}),
            "body": prepared.body,
        }
    )


def independently_imported(job: WalmartWfsReportJob) -> bool:
    """The file import is final, even when the original POST outcome remains unknown."""
    if not (job.status == "imported" and job.finished_at and job.file_ids and not job.error_code):
        return False
    return any(
        isinstance(item, dict)
        and item.get("code") == "WFS_SETTLEMENT_SOURCE_VERIFIED"
        and item.get("submission_ref") == job.submission_ref
        and item.get("files") == job.file_ids
        and isinstance(item.get("source_sha256"), str)
        and len(item["source_sha256"]) == 64
        for item in job.warnings or []
    )


def verified_pending(session: Session, job: WalmartWfsReportJob, now: datetime) -> bool:
    """Only a committed, previously reconciled WFS intent can be isolated."""
    if not (
        job.report_type == "SETTLEMENT"
        and (
            (job.status == "queued" and job.error_code == "WFS_REPORT_SUBMIT_PENDING_REVIEW")
            or independently_imported(job)
        )
        and job.walmart_status == "SUBMIT_UNKNOWN"
        and job.request_id is None
        and job.period_start <= job.period_end
        and job.last_post_at
        and job.last_post_at <= now - timedelta(minutes=61)
        and job.submission_ref == reference(job)
    ):
        return False
    entry = session.scalar(
        select(WalmartWriteLedgerEntry).where(
            WalmartWriteLedgerEntry.idempotency_key == job.submission_ref
        )
    )
    return bool(
        entry
        and entry.outcome == "unknown"
        and entry.store_code == job.store_code
        and entry.actor_uid == GATEWAY_ACTOR
        and entry.operation_key == "report_request_create"
        and entry.approval_ref == job.submission_ref
        and entry.status_code is None
        and not entry.note
        and entry.updated_at <= now - timedelta(minutes=61)
        and entry.request_sha256 == settlement_digest(job)
    )


def independent_settlement(
    session: Session, pending: WalmartWriteLedgerEntry, key: str, digest: str, now: datetime
) -> bool:
    """Verify both committed intents under the store lock. Never close the old claim."""
    if pending.outcome != "unknown" or pending.actor_uid != GATEWAY_ACTOR:
        return False

    def lookup(ref: str) -> WalmartWfsReportJob | None:
        return session.scalars(
            select(WalmartWfsReportJob).where(
                WalmartWfsReportJob.submission_ref == ref,
                WalmartWfsReportJob.store_code == pending.store_code,
                WalmartWfsReportJob.report_type.in_(("SETTLEMENT", "WFS_STORAGE_FEE")),
            )
        ).one_or_none()

    prior, current = lookup(pending.idempotency_key), lookup(key)
    return bool(
        prior
        and current
        and (current.report_type == "SETTLEMENT" or independently_imported(prior))
        and prior.store_id == current.store_id
        and prior.source_account_ref == current.source_account_ref
        and prior.period_end < current.period_start <= current.period_end
        and current.status == "queued"
        and current.walmart_status == "SUBMIT_UNKNOWN"
        and current.request_id is None
        and current.last_post_at is not None
        and current.submission_ref == reference(current)
        and digest == settlement_digest(current)
        and verified_pending(session, prior, now)
    )


def verify_receipt(session: Session, job: WalmartWfsReportJob, data: dict, body: dict) -> None:
    key = job.submission_ref
    if not key:
        return
    if (
        key != reference(job)
        or not job.request_id
        or data.get("requestId") != job.request_id
        or data.get("requestStatus") not in {"RECEIVED", "INPROGRESS", "READY", "ERROR", "FAILED"}
        or data.get("reportType", job.report_type) != job.report_type
    ):
        raise RemoteFailure("WFS_REPORT_RECEIPT_UNVERIFIED")
    # As in SEM, do not release a write claim on the basis of an uncommitted ID.
    factory = sessionmaker(bind=session.get_bind())
    ledger = DbWriteLedger(factory)
    attempt = ledger.pending_attempt(key)
    if attempt is None:
        if ledger.status(key) == "ok":
            return
        raise RemoteFailure("WFS_REPORT_RECEIPT_MISSING")
    prepared = reviewed_registry().prepare(
        "report_request_create",
        params={"reportType": job.report_type, "reportVersion": "v1"},
        body=body,
    )
    expected = sha256_hex(
        {
            "method": prepared.method,
            "path": prepared.path,
            "params": dict(prepared.params or {}),
            "body": prepared.body,
        }
    )
    with factory() as check:
        stored = check.scalar(
            select(WalmartWfsReportJob.id).where(
                WalmartWfsReportJob.id == job.id,
                WalmartWfsReportJob.request_id == job.request_id,
                WalmartWfsReportJob.submission_ref == key,
                WalmartWfsReportJob.store_code == job.store_code,
            )
        )
        entry = check.scalar(
            select(WalmartWriteLedgerEntry).where(WalmartWriteLedgerEntry.idempotency_key == key)
        )
        if (
            not stored
            or entry is None
            or entry.actor_uid != GATEWAY_ACTOR
            or entry.approval_ref != key
            or entry.status_code == 429
            or (entry.note or "").startswith(("wm429:", "manual:", "readback:"))
            or attempt.outcome != "unknown"
            or attempt.store_code != job.store_code
            or attempt.operation_key != "report_request_create"
            or attempt.request_sha256 != expected
        ):
            raise RemoteFailure("WFS_REPORT_RECEIPT_UNVERIFIED")
    ledger.resolve_checked(attempt, outcome="ok", evidence_ref=job.request_id)
