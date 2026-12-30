from datetime import date
from decimal import Decimal

import pytest

from app.modules.wfs_fees.report_sync.storage_periods import boundary_warnings
from tests.modules.wfs_fees import synth as S
from tests.modules.wfs_fees.test_postgresql import _lines, _upload, service, session  # noqa: F401


@pytest.mark.parametrize("kind", ["InboundTransportationFee", "Refund"])
def test_reused_ref_reversed_and_partial_files(service, session, kind):  # noqa: F811
    a = S.fee(kind, "2026-10-16", "7", ref="shared", po=S.CARGO)
    b = S.fee(kind, "2026-10-23", "5", ref="shared", po=S.CARGO)
    assert _upload(service, S.settlement([b]), store_id=S.STORE_A).rows_new == 1
    (first,) = _lines(session, fee_type=kind)
    first.line_key = "legacy"
    session.flush()
    assert _upload(service, S.settlement([a, b]), store_id=S.STORE_A).rows_new == 1
    assert _upload(service, S.settlement([b, a]), store_id=S.STORE_A).rows_new == 0
    assert _upload(service, S.settlement([a]), store_id=S.STORE_A).rows_new == 0
    rows = _lines(session, fee_type=kind)
    assert len(rows) == 2
    assert {row.transaction_date.day: row.amount_usd for row in rows} == {16: -7, 23: -5}
    assert first.line_key == "legacy" and first.transaction_date.day == 23


def test_sunday_and_saturday_storage_boundaries():
    fees = [(date(2026, 8, 7), Decimal("-52.41")), (date(2026, 8, 14), Decimal("-51.76"))]

    def check(a, b, v):
        return boundary_warnings(date(2026, 8, a), date(2026, 8, b), fees, Decimal(v))

    assert check(2, 14, "-95.3112")
    assert check(2, 15, "-105.10")
    assert not check(2, 14, "-104.16351")
    assert not check(1, 14, "-104.17")


@pytest.mark.parametrize("bill_day", [7, 23])
def test_disposal_echo_keeps_original_posting(service, session, bill_day):  # noqa: F811
    from sqlalchemy import select

    from app.modules.walmart_bills.models import WalmartBillLine

    row = session.scalar(
        select(WalmartBillLine).where(
            WalmartBillLine.transaction_description == "WFS Returned Item Disposal Fee"
        )
    )
    row.posted_date = date(2026, 10, bill_day)
    row.customer_order_no = "order1"
    row.partner_gtin = S.GTIN_1
    session.flush()
    fee = S.fee("RC_InventoryDisposalFee", "2026-10-07", "0.55", ref="rc", gtin=S.GTIN_1)
    fee["Order ID"] = "order1"
    _upload(service, S.settlement([fee]), store_id=S.STORE_A)
    later = {**fee, "Transaction Date and Time": "2026-10-23"}
    cases = [[later, fee], [fee, later]]
    if bill_day == 7:
        cases.append([later])
    for lines in cases:
        assert _upload(service, S.settlement(lines), store_id=S.STORE_A).rows_new == 0
        (saved,) = _lines(session, fee_type="RC_InventoryDisposalFee")
        assert saved.transaction_date == date(2026, 10, 7)


def test_check_storage_against_own_bill(session):  # noqa: F811
    from sqlalchemy import select

    from app.modules.walmart_bills.models import WalmartBillPeriod
    from app.modules.wfs_fees.report_sync.storage_periods import check_boundary
    from tests.modules.wfs_fees.test_postgresql import _bill

    _bill(
        session,
        "sun",
        "2026-09-08",
        "2026-08-02",
        "2026-08-15",
        [("WFS StorageFee", "2026-08-07", "-52.41"), ("WFS StorageFee", "2026-08-14", "-51.76")],
    )
    session.flush()
    row = session.scalar(select(WalmartBillPeriod).where(WalmartBillPeriod.report_key == "sun"))
    row.walmart_period_start_date = date(2026, 8, 2)
    row.walmart_period_end_date = date(2026, 8, 16)
    session.flush()
    args = (session, S.STORE_A, date(2026, 8, 2), date(2026, 8, 15), date(2026, 9, 9))
    assert check_boundary(*args, Decimal("-95.31"))
    assert not check_boundary(*args, Decimal("-104.17"))


def test_seller_period_header_replay_preserves_legacy_slots(service, session):  # noqa: F811
    from app.modules.wfs_fees.parsing import _key

    kind = "InboundTransportationFee"
    ref = "shared-weekly"
    days = ["2026-10-07", "2026-10-14", "2026-10-21", "2026-10-28"]
    fees = [
        S.fee(kind, day, amount, ref=ref, po=S.CARGO)
        for day, amount in zip(days, ["5", "5", "4", "3"], strict=True)
    ]
    assert _upload(service, S.settlement(fees), store_id=S.STORE_A).rows_new == 4
    base = _key("settlement", ref)
    for row, slot in zip(_lines(session, fee_type=kind), [3, 4, 1, 2], strict=True):
        row.line_key = base if slot == 1 else _key(base, str(slot))
    session.flush()

    def snapshot():
        return [
            (r.id, r.line_key, r.report_key, r.transaction_date, r.amount_usd)
            for r in _lines(session, fee_type=kind)
        ]

    before = snapshot()
    for subset in [fees[1:2], fees[1::-1], fees[::-1]]:
        csv = S.settlement(subset, seller_center=True).decode("utf-8-sig")
        prefix = "Shop\nReportingPeriod_StartDate,ReportingPeriod_EndDate\n2026-10-01,2026-10-31\n"
        result = _upload(service, (prefix + csv).encode(), store_id=S.STORE_A)
        assert result.status == "parsed" and result.rows_new == 0
        assert snapshot() == before


def test_other_fee_cannot_overwrite_legacy_refund(service, session):  # noqa: F811
    from app.modules.wfs_fees.parsing import _key
    from app.modules.wfs_fees.service import WfsFeeError

    ref = "shared-legacy"
    refund = S.fee("Refund", "2026-10-07", "-4", ref=ref)
    _upload(service, S.settlement([refund]), store_id=S.STORE_A)
    (old,) = _lines(session)
    old.line_key = _key("settlement", ref)
    session.flush()
    other = S.fee("LostInventory", "2026-10-21", "-5", ref=ref)
    with pytest.raises(WfsFeeError) as caught:
        _upload(service, S.settlement([other]), store_id=S.STORE_A)
    assert caught.value.code == "WFS_AMBIGUOUS_REFERENCE"
    assert old.fee_type == "Refund" and old.amount_usd == 4


def test_sync_refund_replay_keeps_shipment_from_richer_report(service, session):  # noqa: F811
    from app.modules.wfs_fees.service import WfsFeeError

    blank = S.fee("Refund", "2026-10-07", "-4", ref="refund-week")
    full = {**blank, "PO Number": S.CARGO}

    def sync(row):
        return _upload(service, S.settlement([row]), store_id=S.STORE_A, origin="sync")

    assert sync(blank).rows_new == 1
    assert sync(full).rows_new == 0
    assert sync(blank).rows_new == 0
    (saved,) = _lines(session)
    assert saved.po_number == S.CARGO
    with pytest.raises(WfsFeeError) as caught:
        sync({**full, "PO Number": "9900002WFA"})
    assert caught.value.code == "WFS_AMBIGUOUS_REFERENCE"
    assert saved.po_number == S.CARGO and saved.amount_usd == 4
