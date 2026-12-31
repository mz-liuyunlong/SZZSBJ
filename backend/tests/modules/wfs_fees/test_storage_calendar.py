"""Synthetic calendar and reconciliation cases. No provider calls."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.modules.walmart_bills.models import WalmartBillPeriod
from app.modules.wfs_fees import period_review
from app.modules.wfs_fees.models import WalmartWfsFeeCheck
from app.modules.wfs_fees.report_sync import schedule, steps, storage_periods
from app.modules.wfs_fees.report_sync.planner import STORAGE
from tests.modules.wfs_fees import synth as S
from tests.modules.wfs_fees.test_postgresql import RK_1020, _bill_lines, _lines, _upload
from tests.modules.wfs_fees.test_postgresql import service as service
from tests.modules.wfs_fees.test_postgresql import session as session
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    T0,
    Clock,
    FakeWalmart,
    _ctx,
    _job,
    _zip,
)
from tests.modules.wfs_fees.test_scoped_backfill import _storage_file

A = S.STORE_A


def day(s):
    return date.fromisoformat(s)


def week(a, b, amount):
    return S.storage(
        [(S.GTIN_1, "MSKU-1", amount, amount, "0")], period=(a, b), total=amount, days=7
    )


def test_midnight_and_partial():
    a, b = day("2026-12-26"), day("2027-01-01")
    assert storage_periods.weekly_gaps(b, a, []) == []
    assert storage_periods.weekly_gaps(day("2027-01-02"), a, []) == [(a, b)]
    assert storage_periods.weekly_gaps(
        day("2027-01-02"),
        a,
        [
            (day("2026-12-28"), day("2026-12-29")),
            (day("2026-12-29"), day("2026-12-30")),
            (day("2026-12-20"), a),
        ],
    ) == [(day("2026-12-27"), day("2026-12-27")), (day("2026-12-31"), b)]


def test_auto_no_payment_and_replay(session):
    _storage_file(session, A, "2026-10-01", "2026-12-25")
    stores = {A: "CN9901"}

    def dates(hour):
        return [
            (j.period_start, j.period_end)
            for j in schedule.preview(session, datetime(2027, 1, 2, hour, tzinfo=UTC), stores)
            if j.report_type == STORAGE
        ]

    assert dates(7) == []
    assert dates(8) == [(day("2026-12-26"), day("2027-01-01"))]
    schedule.schedule(session, datetime(2027, 1, 2, 8, tzinfo=UTC), stores)
    assert dates(9) == []


def test_review_and_completed_windows(session):
    _storage_file(session, A, "2026-10-01", "2026-12-13")
    _job(
        session,
        STORAGE,
        (day("2026-12-16"), day("2026-12-18")),
        status="failed",
        error_code="WFS_REPORT_LIST_INCOMPLETE",
    )
    _job(session, STORAGE, (day("2026-12-19"), day("2026-12-25")), status="empty")
    windows = storage_periods.automatic_windows(
        session, [A], day("2026-12-31"), day("2026-11-16"), day("2026-12-31")
    )
    assert windows == [(A, day("2026-12-14"), day("2026-12-15"))]


def test_download_races_existing_upload(session, service):
    job = _job(
        session,
        STORAGE,
        (day("2026-10-03"), day("2026-10-09")),
        status="submitted",
        request_id="r",
        walmart_status="READY",
    )
    raw = week("2026-10-03", "2026-10-09", "12.40")
    _upload(service, raw, store_id=A)
    ctx = _ctx(service.settings, FakeWalmart(), Clock(T0))
    assert (
        steps.import_report(session, job, _zip(week("2026-10-03", "2026-10-09", "44.00")), ctx)
        == "imported"
    )
    assert [x.amount_usd for x in _lines(session, fee_source="storage")] == [Decimal("-12.40")]


def test_wrong_dates_same_days(session, service):
    job = _job(
        session,
        STORAGE,
        (day("2026-10-03"), day("2026-10-09")),
        status="submitted",
        request_id="r",
        walmart_status="READY",
    )
    ctx = _ctx(service.settings, FakeWalmart(), Clock(T0))
    assert (
        steps.import_report(session, job, _zip(week("2026-10-10", "2026-10-16", "1.00")), ctx)
        == "failed"
    )
    assert job.error_code == "WFS_STORAGE_DAYS_MISMATCH"
    assert not _lines(session, fee_source="storage")


@pytest.mark.parametrize("closed", [False, True])
def test_two_weeks_before_single_bill(session, service, monkeypatch, closed):
    for a, b, amount in [
        ("2026-10-03", "2026-10-09", "12.40"),
        ("2026-10-10", "2026-10-16", "17.60"),
    ]:
        assert _upload(service, week(a, b, amount), store_id=A).rows_new == 1
    assert [row.report_key for row in _lines(session, fee_source="storage")] == [None, None]
    bill = session.scalar(select(WalmartBillPeriod).where(WalmartBillPeriod.report_key == RK_1020))
    bill.walmart_period_start_date = day("2026-10-03")
    bill.walmart_period_end_date = day("2026-10-17")
    _bill_lines(
        session,
        RK_1020,
        [("WFS StorageFee", "2026-10-09", "-12.40"), ("WFS StorageFee", "2026-10-16", "-17.60")],
    )
    monkeypatch.setattr(period_review, "month_is_closed", lambda *a, **kw: closed)
    for _ in range(2):
        period_review.match_late_bills(session, A, {RK_1020})
    rows = _lines(session, fee_source="storage")
    assert len(rows) == 2
    if closed:
        assert all(row.report_key is None for row in rows)
        return
    assert all(row.report_key == RK_1020 for row in rows)
    check = session.get(WalmartWfsFeeCheck, ("primary", A, RK_1020, "StorageFee"))
    assert check.status == "ok" and check.report_amount == Decimal("-30") and check.report_rows == 2


def test_one_week_does_not_hide_second_charge(session, service):
    _bill_lines(
        session,
        RK_1020,
        [("WFS StorageFee", "2026-10-09", "-12.40"), ("WFS StorageFee", "2026-10-16", "-17.60")],
    )
    _upload(
        service,
        S.settlement(
            [
                S.fee("StorageFee", "2026-10-09", "12.40", ref="p1"),
                S.fee("StorageFee", "2026-10-16", "17.60", ref="p2"),
            ]
        ),
        store_id=A,
    )
    _upload(service, week("2026-10-03", "2026-10-09", "12.40"), store_id=A)
    rows = {x.source_ref: x for x in _lines(session, fee_source="settlement")}
    assert rows["p1"].extra.get("superseded_by_file") and not rows["p2"].extra.get(
        "superseded_by_file"
    )
    check = session.get(WalmartWfsFeeCheck, ("primary", A, RK_1020, "StorageFee"))
    assert check.status == "ok" and check.report_amount == Decimal("-30")


def test_overlapping_statements_stay_unassigned(session, service):
    S.storage_bill(session, A, start="2026-10-02", stop="2026-10-17")
    S.storage_bill(session, A, start="2026-10-03", stop="2026-10-17")
    _upload(service, week("2026-10-03", "2026-10-09", "12.40"), store_id=A)
    [row] = _lines(session, fee_source="storage")
    assert row.report_key is None and "待核" in row.bill_match


def test_existing_long_file_and_pending_separate_stores(session):
    _storage_file(session, A, "2026-10-01", "2026-12-25")
    _storage_file(session, S.STORE_B, "2026-10-01", "2026-12-11")
    _job(
        session,
        STORAGE,
        (day("2026-12-12"), day("2026-12-18")),
        store=S.STORE_B,
        status="submitted",
    )
    stores = {A: "CN9901", S.STORE_B: "CN9902"}
    planned = schedule.preview(session, datetime(2027, 1, 2, 8, tzinfo=UTC), stores)
    assert [
        (j.store_id, j.period_start, j.period_end) for j in planned if j.report_type == STORAGE
    ] == [(A, day("2026-12-26"), day("2027-01-01"))]
