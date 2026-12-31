"""Bounded, single-device pilot. The job only targets the configured pilot scope."""

import json
import os
import secrets
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi import Header as HttpHeader
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.config import AppEnvironment, get_settings
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.data_pages.store_names import MISSING_NOTE, store_names
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.integration_sync.models import IntegrationSyncLock, IntegrationSyncRun, utc_now
from app.modules.integration_sync.repository import IntegrationSyncRepository

from .publish import LA, digest, finish, publish
from .reconcile import Report
from .reconciliation import reconcile
from .schemas import ADVERTISERS, KEY, REF, Batch, Claim, Line, Listing, Receipt, Store, Summary
from .task import event, local

router = APIRouter(prefix="/api/ads/billing", tags=["ADS Billing"])
Db = Annotated[Session, Depends(get_db_session)]
Lease = Annotated[str, HttpHeader(alias="X-ADS-Lease", pattern="^[0-9a-f]{64}$")]
Meta = dict[str, str]
META = {"source": "ads_billing", "source_tables": "gov_ads_billing_attempts"}
DEVICE = "device:ads:billing:collect"


def reject() -> ApiError:
    return ApiError(code="ADS_LEASE_CONFLICT", status_code=409)


def staging_preview(db: Session) -> bool:
    # An opt-in demo database may serve synthetic rows. Device routes stay local-only.
    return (
        get_settings().app_env == AppEnvironment.STAGING
        and os.environ.get("ADS_BILLING_STAGING_PREVIEW") == "1"
        and db.scalar(text("SELECT current_database()")) == "ads487_preview"
    )


def access(
    db: Db,
    user: Annotated[Principal, Depends(require_permission("page:ads:billing:view"))],
    refs: Annotated[frozenset[str], Depends(require_source_account_scope)],
) -> dict[str, str]:
    prefix = "pilot" if local() or staging_preview(db) else "ads"
    allowed = sorted(refs.intersection(f"{prefix}:{code}" for code in ADVERTISERS))
    if not allowed:
        raise ApiError(code="FORBIDDEN", status_code=403)

    from .reconciliation import authorized_stores

    if prefix == "pilot":
        # The synthetic pilot uses its own explicitly scoped source, never live invoices.
        return {ref: "" for ref in allowed}
    stores = authorized_stores(db, user, refs, None, billing_only=True)
    return {"ads:" + s.store_code: s.store_id for s in stores}


ReadRefs = Annotated[dict[str, str], Depends(access)]


def device(user: Annotated[Principal, Depends(require_permission(DEVICE))]) -> None:
    if not local() or user.user_id != "ads-pilot-device":
        raise ApiError(code="FORBIDDEN", status_code=403)


@router.post("/device/claim", dependencies=[Depends(device)])
def claim(request: Request, db: Db) -> SuccessEnvelope[Claim | None, Meta]:
    repo = IntegrationSyncRepository(db)
    # A single transaction serializes competing polls even before the first lock exists.
    db.execute(text("SELECT pg_advisory_xact_lock(2501497124)"))
    job = None
    if not repo.get_lock_for_interface("walmart", KEY):
        key = db.scalar(
            text("""
            SELECT r.id FROM gov_integration_sync_runs r
            JOIN gov_ads_billing_attempts a ON a.run_id=r.id
            JOIN gov_integration_sync_configs c ON c.interface_id=r.interface_id
                AND c.source_account_ref=r.source_account_ref
            WHERE r.status='queued' AND r.provider='walmart' AND r.interface_key=:key
                AND r.source_account_ref=:ref AND a.stage='waiting' AND c.is_enabled
                AND a.expires_at>now() ORDER BY r.queued_at LIMIT 1 FOR UPDATE OF r
        """),
            dict(key=KEY, ref=REF),
        )
        run = repo.get_run_for_update(key) if key else None
        if run and run.window_start and run.window_end:
            token = secrets.token_hex(32)
            now = utc_now()
            expires = now + timedelta(seconds=180)
            db.add(
                IntegrationSyncLock(
                    provider="walmart",
                    interface_key=KEY,
                    run_id=run.id,
                    lock_token_hash=digest(token),
                    acquired_at=now,
                    heartbeat_at=now,
                    expires_at=expires,
                )
            )
            db.execute(
                text("""UPDATE gov_ads_billing_attempts
                SET stage='collecting',lease_hash=:hash,expires_at=:expires WHERE run_id=:id"""),
                dict(hash=digest(token), expires=expires, id=run.id),
            )
            run.started_at = now
            event(db, run, "ADS_WINDOWS_CLAIMED", "running")
            job = Claim(
                run_id=run.id,
                lease=token,
                start=run.window_start.astimezone(LA).date(),
                end=run.window_end.astimezone(LA).date(),
            )
    db.commit()
    return success_response(request, data=job, meta=META)


def held(db: Session, key: UUID, lease: str) -> tuple[IntegrationSyncRun, Receipt, str | None]:
    repo = IntegrationSyncRepository(db)
    run = repo.get_run_for_update(key)
    row = db.execute(
        text("""SELECT stage,lease_hash,digest,receipt FROM gov_ads_billing_attempts
        WHERE run_id=:id FOR UPDATE"""),
        dict(id=key),
    ).one_or_none()
    if (
        not run
        or run.interface_key != KEY
        or run.source_account_ref != REF
        or not row
        or not secrets.compare_digest(row.lease_hash or "", digest(lease))
    ):
        raise reject()
    if row.receipt:
        return run, Receipt.model_validate(row.receipt), row.digest
    lock = repo.get_lock_for_run_for_update(key)
    if run.status != "running" or not lock or lock.expires_at <= utc_now():
        raise reject()
    return run, Receipt(run_id=key, stage=row.stage), row.digest


@router.post("/device/{run_id}/heartbeat", dependencies=[Depends(device)])
def heartbeat(
    run_id: UUID, lease: Lease, request: Request, db: Db
) -> SuccessEnvelope[Receipt, Meta]:
    run, result, _ = held(db, run_id, lease)
    if result.stage != "collecting":
        raise reject()
    lock = IntegrationSyncRepository(db).get_lock_for_run_for_update(run.id)
    if not lock or not run.started_at or utc_now() - run.started_at > timedelta(minutes=30):
        raise reject()
    lock.heartbeat_at = utc_now()
    lock.expires_at = lock.heartbeat_at + timedelta(seconds=180)
    db.execute(
        text("UPDATE gov_ads_billing_attempts SET expires_at=:e WHERE run_id=:id"),
        dict(e=lock.expires_at, id=run.id),
    )
    db.commit()
    return success_response(request, data=result, meta=META)


@router.post("/device/{run_id}/result", dependencies=[Depends(device)])
def submit(
    run_id: UUID,
    lease: Lease,
    request: Request,
    db: Db,
    payload: Batch | Literal["ADS_CAPTURE_FAILED"],
) -> SuccessEnvelope[Receipt, Meta]:
    run, result, prior = held(db, run_id, lease)
    raw = payload if isinstance(payload, str) else payload.model_dump_json()
    fingerprint = digest(raw)
    if prior and prior != fingerprint:
        raise reject()
    if result.stage == "collecting":
        if len(raw.encode()) > 8_000_000:
            raise ApiError(code="ADS_BATCH_LIMIT", status_code=413)
        db.execute(
            text("UPDATE gov_ads_billing_attempts SET digest=:d WHERE run_id=:id"),
            dict(d=fingerprint, id=run.id),
        )
        if isinstance(payload, str):
            result.stage = "failed"
            finish(db, run, result, payload)
        else:
            lock = IntegrationSyncRepository(db).get_lock_for_run_for_update(run.id)
            if not lock:
                raise reject()
            lock.expires_at = utc_now() + timedelta(minutes=10)
            db.execute(
                text("""UPDATE gov_ads_billing_attempts SET stage='received',
                payload=CAST(:body AS jsonb),expires_at=:e WHERE run_id=:id"""),
                dict(body=raw, id=run.id, e=lock.expires_at),
            )
            code = "ADS_EXPORT_RECEIVED" if payload.source == "windows_export" else "ADS_RECEIVED"
            event(db, run, code, "running")
            result.stage = "received"
            db.commit()
    if result.stage == "received":
        db.commit()
        publish.delay(str(run_id))
    return success_response(request, data=result, meta=META)


@router.get("/device/{run_id}/receipt", dependencies=[Depends(device)])
def receipt(run_id: UUID, lease: Lease, request: Request, db: Db) -> SuccessEnvelope[Receipt, Meta]:
    _, result, _ = held(db, run_id, lease)
    return success_response(request, data=result, meta=META)


@router.get(
    "/reconciliation",
    response_model=SuccessEnvelope[Report, Meta],
    summary="ADS 广告账期、投放和付款证据核对",
    dependencies=[Depends(require_permission("page:ads:billing:view"))],
)
def reconciliation(
    request: Request,
    db: Db,
    user: Annotated[Principal, Depends(require_permission("page:finance:settlement-profit:view"))],
    refs: Annotated[frozenset[str], Depends(require_source_account_scope)],
    month: Annotated[str, Query(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")],
    store_code: Annotated[str | None, Query(pattern=r"^[A-Z]{2}[0-9]{4}$")] = None,
    page: Annotated[int, Query(ge=1, le=10000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    method: Literal["CREDIT_CARD_PANGAEA", "SELLER_CENTER_DEDUCTION"] | None = None,
    issue: Annotated[str | None, Query(min_length=1, max_length=30)] = None,
) -> SuccessEnvelope[Report, Meta]:
    return success_response(
        request,
        data=reconcile(db, user, refs, month, store_code, page, page_size, issue, method),
        meta={
            **META,
            "source_tables": (
                "fact_ads_billing_invoices, fact_ads_billing_invoice_items, "
                "mart_walmart_bill_periods, ods_lingxing_walmart_bill_lines, "
                "gov_walmart_ad_daily_coverage, fact_walmart_ad_item_sp_daily"
            ),
        },
    )


@router.get("/invoices")
def invoices(request: Request, db: Db, refs: ReadRefs) -> SuccessEnvelope[Listing, Meta]:
    rows = (
        db.execute(
            text("""
        SELECT * FROM fact_ads_billing_invoices
        WHERE source_account_ref=ANY(:refs) AND is_current
        AND (source_account_ref LIKE 'pilot:%'
             OR store_id=CAST(:stores AS jsonb)->>source_account_ref)
        ORDER BY transaction_date DESC,invoice_id DESC,store_id LIMIT 4001
    """),
            dict(refs=list(refs), stores=json.dumps(refs)),
        )
        .mappings()
        .all()
    )
    if len(rows) > 4000:
        raise ApiError(code="ADS_LIST_LIMIT", status_code=409)
    names = store_names(db, {row["store_id"] for row in rows})
    stores = {}
    for row in rows:
        code = row["source_account_ref"].split(":", 1)[1]
        sid = row["store_id"]
        if ADVERTISERS[code] != row["advertiser_id"]:
            raise ApiError(code="ADS_STORE_MISMATCH", status_code=409)
        name = names.get(sid, MISSING_NOTE).removeprefix(code + "-")
        stores[code] = Store(
            store_id=sid, store_code=code, advertiser_id=ADVERTISERS[code], store_name=name
        )
    data = Listing(
        is_preview=staging_preview(db),
        last_success=db.scalar(
            text("""SELECT max(finished_at) FROM gov_integration_sync_runs
            WHERE source_account_ref=ANY(:refs) AND interface_key=:key AND status='succeeded'
        """),
            dict(refs=list(refs), key=KEY),
        ),
        stores=[stores[k] for k in sorted(stores)],
        invoices=[Summary.model_validate({k: r[k] for k in Summary.model_fields}) for r in rows],
    )
    return success_response(
        request, data=data, meta={**META, "source_tables": "fact_ads_billing_invoices"}
    )


@router.get("/invoices/{invoice_id}")
def lines(
    invoice_id: UUID, request: Request, db: Db, refs: ReadRefs
) -> SuccessEnvelope[list[Line], Meta]:
    rows = (
        db.execute(
            text("""SELECT l.campaign_id,l.campaign_name,l.source_system,
        l.source_system_id,l.charge,l.ad_spend FROM fact_ads_billing_invoice_items l
        JOIN fact_ads_billing_invoices h ON h.id=l.invoice_version_id
        WHERE h.id=:id AND h.source_account_ref=ANY(:refs) AND h.is_current
        AND (h.source_account_ref LIKE 'pilot:%'
             OR h.store_id=CAST(:stores AS jsonb)->>h.source_account_ref)
        AND h.advertiser_id=(CAST(:accounts AS jsonb)->>split_part(h.source_account_ref,':',2))
        ORDER BY l.charge DESC,l.source_row_no"""),
            dict(
                id=invoice_id,
                refs=list(refs),
                stores=json.dumps(refs),
                accounts=json.dumps(ADVERTISERS),
            ),
        )
        .mappings()
        .all()
    )
    if not rows:
        raise ApiError(code="ADS_NOT_FOUND", status_code=404)
    return success_response(
        request,
        data=[Line.model_validate(r) for r in rows],
        meta={**META, "source_tables": "fact_ads_billing_invoice_items"},
    )
