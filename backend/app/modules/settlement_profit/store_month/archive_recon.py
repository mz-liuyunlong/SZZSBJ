"""只读补齐旧账期核对证据，不更新应付、配对或审核。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.walmart_bills.models import WalmartBillPeriod as Bill
from app.modules.walmart_bills.models import WalmartReconReportPage as Page
from app.modules.walmart_bills.payout_service import store_code
from app.modules.walmart_bills.recon_payout import (
    PaymentSummary,
    ReconPayoutError,
    extract_payment_summary,
    utc_now,
)
from app.modules.walmart_bills.recon_payout_sync import (
    PERIOD_END_TOLERANCE_DAYS,
    RECON_PAYOUT_START,
    _digest,
    _read_report,
)


def _offline(*args, **kwargs):
    raise RuntimeError("settlement evidence must be local")


def summary(session: Session, row: Bill, *, header_only: bool = False) -> PaymentSummary | None:
    if (
        row.walmart_total_payable is not None
        or row.walmart_synced_at
        or row.walmart_account_rows
        or row.report_date >= RECON_PAYOUT_START
        or row.status == "voided"
        or row.line_count <= 0
    ):
        return None
    key = (row.source_account_ref, row.store_id, row.report_date, 0)
    page = session.get(Page, key)
    if page is None or page.store_code != store_code(row.store_name, row.store_id):
        return None
    try:
        if header_only:
            # 列表只核验快照所用应付，计算时须验证整批分页。
            if _digest(page.payload) != page.sha256:
                return None
            data = extract_payment_summary(row.report_date, page.payload)
        else:
            data = _read_report(
                session,
                call=_offline,
                store_id=row.store_id,
                store_code=page.store_code,
                source_account_ref=row.source_account_ref,
                report_date=row.report_date,
                now=utc_now(),
                resume=True,
                cache_only=True,
            )
            if data.page_rows != row.line_count + 1:
                return None
    except ReconPayoutError as exc:
        if str(exc) == "WALMART_RECON_BUSY":
            raise
        return None
    if (
        row.currency_code != data.currency_code
        or not data.period_start_date
        or not data.period_end_date
        or data.period_start_date > data.period_end_date
        or not row.period_end_date
        or abs((data.period_end_date - row.period_end_date).days) > PERIOD_END_TOLERANCE_DAYS
    ):
        return None
    return data


def for_month(session: Session, rows: list[Bill]) -> dict[str, PaymentSummary]:
    from collections import Counter

    counts = Counter((r.store_id, r.report_date) for r in rows)
    return {
        r.report_key: data
        for r in rows
        if counts[r.store_id, r.report_date] == 1 and (data := summary(session, r))
    }


def payable_index(session: Session, index: dict, account: str) -> None:
    missing = {
        (sid, key)
        for (sid, key), (_, payable, day, _, _) in index.items()
        if payable is None and day < RECON_PAYOUT_START
    }
    if not missing:
        return
    from sqlalchemy import tuple_

    rows = session.scalars(
        select(Bill).where(
            Bill.source_account_ref == account, tuple_(Bill.store_id, Bill.report_key).in_(missing)
        )
    )
    for row in rows:
        data = summary(session, row, header_only=True)
        if data:
            key = (row.store_id, row.report_key)
            count, _, day, start, end = index[key]
            index[key] = (count, data.total_payable, day, start, end)
