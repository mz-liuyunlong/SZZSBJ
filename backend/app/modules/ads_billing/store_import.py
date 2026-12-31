"""Offline, one store per transaction. No HTTP endpoint or production credentials."""

import argparse
import sys
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import AppEnvironment, get_settings
from app.db.session import get_session_factory
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    utc_now,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository

from .publish import finish, write_invoice
from .schemas import ADVERTISERS, HANDLER, KEY, PATH, Receipt, StoreBatch
from .task import local


def check(batch: StoreBatch) -> None:
    if ADVERTISERS.get(batch.store_code) != batch.advertiser_id:
        raise ValueError("unbound account")
    if batch.currency_code != "USD":
        raise ValueError("billing currency")
    if batch.captured_at > utc_now() + timedelta(minutes=2):
        raise ValueError("future export")
    if len({i.invoice_id for i in batch.invoices}) != len(batch.invoices):
        raise ValueError("duplicate invoice")
    for i in batch.invoices:
        if (
            i.period_start > i.period_end
            or sum(row.charge for row in i.lines) != i.total_delivery_amount
            or i.total_delivery_amount - i.credit_amount != i.net_billable_amount
            or i.amount
            not in (i.net_billable_amount + i.tax_amount, i.total_delivery_amount + i.tax_amount)
        ):
            raise ValueError("reconciliation")


def resolve_store(db: Session, code: str) -> tuple[str, str]:
    if local():
        ref = "pilot:" + code
        return ref, ref
    if get_settings().app_env != AppEnvironment.PRODUCTION:
        raise ValueError("unsupported environment")
    return official_store(db, code)


def official_store(db: Session, code: str) -> tuple[str, str]:
    if code not in ADVERTISERS:
        raise ValueError("store mapping")
    matches = db.execute(
        text("""
        SELECT store_id,
            (SELECT m.store_id FROM biz_walmart_ad_account_store_mapping m
             JOIN dim_walmart_advertisers a USING (source_account_ref, advertiser_id)
             WHERE m.source_account_ref='primary' AND m.advertiser_id=:adv
               AND m.mapping_status='confirmed'
               AND (a.store_id IS NULL OR a.store_id=m.store_id)) AS confirmed_store
        FROM dim_lingxing_stores
        WHERE source_account_ref='primary'
        AND (lower(platform_code)='walmart' OR lower(platform_code_raw)='walmart'
             OR lower(platform_name_raw) IN ('walmart','沃尔玛'))
        AND btrim(store_name) LIKE :prefix
    """),
        {"prefix": code + "-%", "adv": ADVERTISERS[code]},
    ).all()
    # The dimension identifies the store. Billing currency belongs to the ad account.
    if (
        len(matches) != 1
        or not matches[0].store_id.isdecimal()
        or matches[0].confirmed_store != matches[0].store_id
    ):
        raise ValueError("store mapping")
    return "ads:" + code, matches[0].store_id


def ingest(db: Session, batch: StoreBatch, *, commit: bool = False) -> Receipt:
    check(batch)
    ref, store_id = resolve_store(db, batch.store_code)
    db.execute(text("SELECT pg_advisory_xact_lock(2501497124)"))
    repo = IntegrationSyncRepository(db)
    interface = repo.get_interface_by_key("walmart", KEY)
    if not interface:
        interface = IntegrationInterface(
            id=uuid4(),
            provider="walmart",
            interface_key=KEY,
            method="POST",
            display_name="沃尔玛 ADS 账单",
            endpoint_path=PATH,
            request_kind="offset_page",
            handler_key=HANDLER,
            contract_version="v1",
            outbound_enabled=False,
        )
        db.add(interface)
        db.flush()
    if interface.handler_key != HANDLER or repo.get_lock_for_interface("walmart", KEY):
        raise ValueError("interface busy or mismatched")
    if not repo.get_config_by_scope(interface.id, ref):
        db.add(
            IntegrationSyncConfig(
                interface_id=interface.id,
                source_account_ref=ref,
                page_size=500,
                max_pages=1,
                max_attempts=1,
                is_enabled=False,
                schedule_enabled=False,
            )
        )
    if db.scalar(
        text("""SELECT 1 FROM fact_ads_billing_invoices WHERE source_account_ref=:ref
             AND (store_id<>:sid OR advertiser_id<>:adv) LIMIT 1"""),
        dict(ref=ref, sid=store_id, adv=batch.advertiser_id),
    ):
        raise ValueError("mapping changed")
    now = utc_now()
    run = IntegrationSyncRun(
        id=uuid4(),
        interface_id=interface.id,
        provider="walmart",
        interface_key=KEY,
        source_account_ref=ref,
        trigger_type="import",
        status="running",
        idempotency_key="ads-import-" + uuid4().hex,
        reason="ADS offline import " + batch.store_code,
        queued_at=now,
        started_at=now,
        records_seen=len(batch.invoices),
    )
    db.add(run)
    db.flush()
    db.execute(
        text(
            "INSERT INTO gov_ads_billing_attempts(run_id,stage,expires_at) "
            "VALUES(:id,'received',now())"
        ),
        {"id": run.id},
    )
    result = Receipt(run_id=run.id, stage="published" if commit else "preview")
    write_batch(db, run, batch, result, ref, store_id)
    if commit:
        finish(db, run, result, None)
    else:
        db.rollback()
    return result


def write_batch(
    db: Session,
    run: IntegrationSyncRun,
    batch: StoreBatch,
    result: Receipt,
    ref: str,
    store_id: str,
) -> None:
    for i in batch.invoices:
        action = write_invoice(db, run, batch, i, source=ref, store_id=store_id)
        setattr(result, action, getattr(result, action) + 1)
        result.total += i.amount
        result.lines += len(i.lines)
    run.records_written = result.inserted + result.updated


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    try:
        data = StoreBatch.model_validate_json(sys.stdin.buffer.read(8000001))
        with get_session_factory()() as session:
            print(ingest(session, data, commit=args.commit).model_dump_json())
    except Exception as exc:
        sys.exit(f"ADS import rejected ({type(exc).__name__})")
