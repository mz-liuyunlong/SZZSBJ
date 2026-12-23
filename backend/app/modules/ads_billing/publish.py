"""Verify the single-store envelope before making any version visible."""

import hashlib
import json
from datetime import timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.integration_sync.models import IntegrationSyncRun, utc_now
from app.modules.integration_sync.repository import IntegrationSyncRepository

from .schemas import KEY, REF, Batch, Invoice, Receipt, StoreBatch
from .task import event, local

LA = ZoneInfo("America/Los_Angeles")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def validate(batch: Batch) -> None:
    ids = {i.invoice_id for i in batch.invoices}
    if (
        len(ids) != len(batch.invoices)
        or len(ids) != len(batch.verified_ids)
        or ids != set(batch.verified_ids)
    ):
        raise ValueError("coverage")
    for i in batch.invoices:
        if not (
            i.payment_status == "PAID"
            and batch.start <= i.transaction_date <= batch.end
            and i.period_start <= i.period_end
            and sum(line.charge for line in i.lines) == i.total_delivery_amount
            and i.total_delivery_amount - i.credit_amount == i.net_billable_amount
            and i.net_billable_amount + i.tax_amount == i.amount
        ):
            raise ValueError("reconciliation")


def write_invoice(
    session: Session,
    run: IntegrationSyncRun,
    batch: Batch | StoreBatch,
    i: Invoice,
    *,
    source: str = REF,
    store_id: str = REF,
) -> str:
    header = i.model_dump(exclude={"lines"})
    fingerprint = digest(
        json.dumps(header, sort_keys=True, default=str)
        + json.dumps(sorted(line.model_dump_json() for line in i.lines))
    )
    params = dict(source=source, adv=batch.advertiser_id, invoice=i.invoice_id)
    old = session.execute(
        text("""
        SELECT id,version_no,content_hash,captured_at FROM fact_ads_billing_invoices
        WHERE source_account_ref=:source AND advertiser_id=:adv AND invoice_id=:invoice
        AND is_current FOR UPDATE"""),
        params,
    ).one_or_none()
    if old:
        if old.content_hash == fingerprint:
            return "unchanged"
        if (
            isinstance(batch, Batch) and batch.source == "windows_export"
        ) or old.captured_at >= batch.captured_at:
            raise ValueError("stale")
        session.execute(
            text("UPDATE fact_ads_billing_invoices SET is_current=false WHERE id=:id"),
            {"id": old.id},
        )
    key = uuid4()
    session.execute(
        text("""
        INSERT INTO fact_ads_billing_invoices
        (id, run_id, source_account_ref, store_id, advertiser_id, invoice_id, transaction_date,
         period_start, period_end, currency_code, amount, total_delivery_amount,
         net_billable_amount, credit_amount, tax_amount, payment_method, payment_status,
         bill_type, captured_at, content_hash, version_no, is_current)
        VALUES (:id,:run,:source,:store,:adv,:invoice,:transaction_date,:period_start,:period_end,
        'USD',:amount,:total_delivery_amount,:net_billable_amount,:credit_amount,:tax_amount,
        :payment_method,:payment_status,:bill_type,:captured,:hash,:version,true)
    """),
        dict(
            **header,
            **params,
            store=store_id,
            id=key,
            run=run.id,
            captured=batch.captured_at,
            hash=fingerprint,
            version=old.version_no + 1 if old else 1,
        ),
    )
    session.execute(
        text("""
        INSERT INTO fact_ads_billing_invoice_items
        (invoice_version_id,source_row_no,campaign_id,campaign_name,source_system,
         source_system_id,charge,ad_spend,currency_code)
        VALUES (:id,:n,:campaign_id,:campaign_name,:source_system,:source_system_id,
                :charge,:ad_spend,'USD')
    """),
        [dict(id=key, n=n, **line.model_dump()) for n, line in enumerate(i.lines, 1)],
    )
    return "updated" if old else "inserted"


def finish(session: Session, run: IntegrationSyncRun, result: Receipt, error: str | None) -> None:
    repo = IntegrationSyncRepository(session)
    lock = repo.get_lock_for_run_for_update(run.id)
    if lock:
        repo.delete_lock(lock)
    session.execute(
        text("""
        UPDATE gov_ads_billing_attempts SET stage=:stage,payload=NULL,receipt=CAST(:data AS jsonb)
        WHERE run_id=:id"""),
        dict(id=run.id, stage=result.stage, data=result.model_dump_json()),
    )
    run.error_code = error
    run.error_message = "ADS 采集未通过校验，请检查采集机和账单范围" if error else None
    run.finished_at = utc_now()
    event(session, run, error or "ADS_PUBLISHED", "failed" if error else "succeeded")
    session.commit()


@celery_app.task(name="ads_billing.publish", ignore_result=True)  # type: ignore[untyped-decorator]
def publish(run_id: str) -> None:
    if not local():
        return
    with get_session_factory()() as session:
        repo = IntegrationSyncRepository(session)
        run = repo.get_run_for_update(UUID(run_id))
        if (
            not run
            or run.interface_key != KEY
            or run.source_account_ref != REF
            or run.status != "running"
        ):
            return
        lock = repo.get_lock_for_run_for_update(run.id)
        if not lock or lock.expires_at <= utc_now():
            return
        raw = session.scalar(
            text("""
            SELECT payload FROM gov_ads_billing_attempts WHERE run_id=:id AND stage='received'
            FOR UPDATE"""),
            {"id": run.id},
        )
        if not raw:
            return
        result = Receipt(run_id=run.id, stage="published")
        try:
            with session.begin_nested():
                batch = Batch.model_validate(raw)
                validate(batch)
                if (
                    not run.window_start
                    or not run.window_end
                    or not run.started_at
                    or batch.start != run.window_start.astimezone(LA).date()
                    or batch.end != run.window_end.astimezone(LA).date()
                    or batch.captured_at > utc_now() + timedelta(minutes=2)
                    or (
                        batch.source == "live"
                        and batch.captured_at < run.started_at - timedelta(minutes=2)
                    )
                    or (
                        batch.source == "windows_export"
                        and (
                            run.trigger_type != "manual"
                            or batch.captured_at.astimezone(LA).date() != batch.end
                        )
                    )
                ):
                    raise ValueError("window")
                for invoice in batch.invoices:
                    change = write_invoice(session, run, batch, invoice)
                    setattr(result, change, getattr(result, change) + 1)
                    result.total += invoice.amount
                    result.lines += len(invoice.lines)
                run.records_seen = len(batch.invoices)
                run.records_written = result.inserted + result.updated
        except ValueError:
            finish(session, run, Receipt(run_id=run.id, stage="failed"), "ADS_REVIEW_REQUIRED")
            return
        finish(session, run, result, None)


def recover_handoffs(session: Session) -> None:
    """Repair missing publishes after broker interruption, without reacquiring the browser."""
    if not local() or not IntegrationSyncRepository(session).get_interface_by_key("walmart", KEY):
        return
    ids = list(
        session.scalars(
            text("""
        SELECT r.id FROM gov_integration_sync_runs r
        JOIN gov_ads_billing_attempts a ON a.run_id=r.id
        WHERE r.interface_key=:key AND r.source_account_ref=:ref
          AND a.stage IN ('waiting','received','collecting')
          AND (a.expires_at<=now() OR r.status IN ('failed','canceled')
               OR (a.stage='received' AND a.expires_at<now()+interval '9 minutes'))
        ORDER BY a.expires_at LIMIT 25 FOR UPDATE OF r SKIP LOCKED
    """),
            dict(key=KEY, ref=REF),
        )
    )
    retry = []
    for key in ids:
        run = session.get(IntegrationSyncRun, key)
        if not run:
            continue
        if run.status == "queued":
            run.finished_at = utc_now()
            run.error_code = "ADS_DEVICE_OFFLINE"
            run.error_message = "采集机未在两小时内领取任务"
            event(session, run, run.error_code, "failed")
        if run.status in ("failed", "canceled"):
            session.execute(
                text("""UPDATE gov_ads_billing_attempts
                SET payload=NULL, stage='failed', lease_hash=NULL WHERE run_id=:id"""),
                dict(id=key),
            )
        elif run.status == "running":
            retry.append(str(key))
    session.commit()
    for run_id in retry:
        publish.delay(run_id)
