"""Read an authorized monthly slice. No payment state changes or external calls."""

from calendar import monthrange
from collections import Counter
from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import PREVIEW_PRINCIPAL_ID, Principal
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.models import utc_now
from app.modules.settlement_profit.store_month.ad_billing import WPA, Billing
from app.modules.settlement_profit.store_month.ad_billing import Debit as BillKey
from app.modules.settlement_profit.store_month.sources import AdReports, read_ads

from .reconcile import WINDOW, Debit, Report, compare
from .schemas import ADVERTISERS, Store, Summary


def authorized_stores(
    db: Session, user: Principal, refs: frozenset[str], requested: str | None
) -> list[Store]:
    denied = ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    if (
        "primary" not in refs
        or user.user_id == PREVIEW_PRINCIPAL_ID
        or not user.user_id.isdecimal()
    ):
        raise denied
    grants = RbacRepository(db).resolve_user_data_scope(
        user_id=int(user.user_id), scope_type="store"
    )
    codes = [c for c in ADVERTISERS if "ads:" + c in refs]
    if not grants or not codes or (requested and requested not in codes):
        raise denied
    rows = db.execute(
        text("""
        SELECT store_id, btrim(store_name) AS name,split_part(btrim(store_name),'-',1) AS code
        FROM dim_lingxing_stores WHERE source_account_ref='primary'
        AND (lower(platform_code)='walmart' OR lower(platform_code_raw)='walmart'
          OR lower(platform_name_raw) IN ('walmart','沃尔玛'))
        AND split_part(btrim(store_name),'-',1)=ANY(:codes)
        ORDER BY code"""),
        {"codes": codes},
    ).all()
    counts = Counter(r.code for r in rows)
    ids = Counter(r.store_id for r in rows)
    stores = []
    for r in rows:
        if "*" not in grants and r.store_id not in grants:
            continue
        if (
            counts[r.code] != 1
            or ids[r.store_id] != 1
            or not r.store_id.isdecimal()
            or not r.name.startswith(r.code + "-")
        ):
            raise ApiError(code="ADS_STORE_MISMATCH", status_code=409)
        stores.append(
            Store(
                store_id=r.store_id,
                store_code=r.code,
                store_name=r.name.split("-", 1)[1],
                advertiser_id=ADVERTISERS[r.code],
            )
        )
    if not stores or (requested and requested not in {s.store_code for s in stores}):
        raise denied
    return stores


def read_debits(db: Session, sid: str, first: date, last: date) -> list[Debit]:
    rows = db.execute(
        text("""
        SELECT l.report_key,l.posted_date,l.amount,p.walmart_synced_at,
        p.walmart_account_rows_complete,
        (SELECT jsonb_agg(r) FROM jsonb_array_elements(p.walmart_account_rows::jsonb) r
        WHERE r->>'Transaction Description'=:wpa) AS evidence,
        count(*) over(partition by l.report_key,l.posted_date,l.amount) AS copies
        FROM ods_lingxing_walmart_bill_lines l
        LEFT JOIN mart_walmart_bill_periods p USING(source_account_ref,store_id,report_key)
        WHERE l.source_account_ref='primary' AND l.store_id=:sid
        AND l.delete_flag=0 AND l.missing_since IS NULL AND p.status IS DISTINCT FROM 'voided'
        AND l.transaction_description=:wpa AND l.currency_code='USD'
        AND (p.currency_code IS NULL OR p.currency_code='USD')
        AND l.posted_date BETWEEN :lo AND :hi ORDER BY l.posted_date,l.line_key
    """),
        dict(sid=sid, wpa=WPA, lo=first, hi=last),
    )
    result = []
    for row in rows:
        evidence = Billing()
        evidence.add_period(row.report_key, row.evidence or [])
        cycles = evidence.cycles.get(BillKey(row.report_key, row.posted_date, row.amount), [])
        days = cycles[0] if len(cycles) == row.copies == 1 else ()
        result.append(
            Debit(
                posted=row.posted_date,
                amount=row.amount,
                start=min(days, default=None),
                end=max(days, default=None),
                complete=row.walmart_account_rows_complete if row.walmart_synced_at else None,
                corroborated=bool(days),
            )
        )
    return result


def load_store(
    db: Session, report: Report, store: Store, first: date, last: date, method: str | None
) -> None:
    rows = (
        db.execute(
            text("""
        WITH current_invoices AS (
          SELECT * FROM fact_ads_billing_invoices WHERE is_current AND source_account_ref=:ref
        ), target AS (
          SELECT period_start,period_end FROM current_invoices
          WHERE transaction_date BETWEEN :first AND :last
        )
        SELECT h.*, (SELECT sum(l.charge) FROM fact_ads_billing_invoice_items l
            WHERE l.invoice_version_id=h.id HAVING bool_and(l.currency_code='USD')) AS charges
        FROM current_invoices h WHERE h.transaction_date BETWEEN :lo AND :hi OR EXISTS (
            SELECT 1 FROM target t
            WHERE t.period_start<=h.period_end AND t.period_end>=h.period_start)
        ORDER BY h.transaction_date,h.invoice_id
    """),
            dict(
                ref="ads:" + store.store_code,
                first=first,
                last=last,
                lo=first - 2 * WINDOW,
                hi=last + 2 * WINDOW,
            ),
        )
        .mappings()
        .all()
    )
    headers = []
    charges: dict[str, Decimal] = {}
    for row in rows:
        if (
            row["store_id"] != store.store_id
            or row["advertiser_id"] != store.advertiser_id
            or row["currency_code"] != "USD"
        ):
            raise ApiError(code="ADS_STORE_MISMATCH", status_code=409)
        headers.append(Summary.model_validate({k: row[k] for k in Summary.model_fields}))
        if row["charges"] is not None:
            charges[str(row["id"])] = row["charges"]
    targets = [i for i in headers if first <= i.transaction_date <= last]
    ads = AdReports()
    if targets:
        start = min(i.period_start for i in targets)
        end = max(i.period_end for i in targets)
        if (end - start).days > 366:
            raise ApiError(code="ADS_PERIOD_RANGE", status_code=409)
        ads = read_ads(
            db, store_id=store.store_id, start=start, end=end, advertiser_id=store.advertiser_id
        )
    debits = read_debits(db, store.store_id, first - WINDOW, last + WINDOW)
    compare(report, store, first, last, headers, charges, debits, ads, method)


def reconcile(
    db: Session,
    user: Principal,
    refs: frozenset[str],
    month: str,
    store_code: str | None,
    page: int,
    page_size: int,
    issue: str | None,
    method: str | None = None,
) -> Report:
    stores = authorized_stores(db, user, refs, store_code)
    first = date.fromisoformat(month + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    result = Report(stores=stores, checked_at=utc_now())
    for store in stores:
        if not store_code or store.store_code == store_code:
            load_store(db, result, store, first, last, method)
    if issue:
        result.cycles = [c for c in result.cycles if issue in c.issues]
        if issue != "未关联流水":
            result.unlinked = []
    result.total = len(result.cycles) + len(result.unlinked)
    start = (page - 1) * page_size
    offset = len(result.cycles)
    result.cycles = result.cycles[start : start + page_size]
    result.unlinked = result.unlinked[max(0, start - offset) : max(0, start + page_size - offset)]
    return result
