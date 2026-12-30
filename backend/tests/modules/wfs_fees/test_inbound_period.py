"""Monthly inbound reports are not necessarily charged in the month-end bill."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

import tests.modules.wfs_fees.synth as S
from app.modules.wfs_fees.inbound_period import MATCH, PENDING
from app.modules.wfs_fees.models import SUPERSEDED_BY_KEY, WalmartWfsFeeLine
from app.modules.wfs_fees.period_review import match_late_bills
from tests.modules.wfs_fees.test_period_read import read
from tests.modules.wfs_fees.test_period_review import enable
from tests.modules.wfs_fees.test_postgresql import RK_1020, RK_1103, _lines, _upload
from tests.modules.wfs_fees.test_postgresql import service as service
from tests.modules.wfs_fees.test_postgresql import session as session

FEE = "InboundTransportationFee"
PERIOD = ("2026-10-01", "2026-10-30")


def monthly(amount="10.00"):
    return S.inbound([(S.CARGO, "2026-10-05", "Parcel", "Base", "$" + amount)], PERIOD)


def charge(amount, ref, day="2026-10-09", cargo=S.CARGO):
    return S.fee(FEE, day, amount, ref=ref, po=cargo)


@pytest.mark.parametrize("detail_first", [True, False])
def test_inbound_matches_only_its_shipment_and_recovers_on_withdrawal(
    session, service, detail_first
):
    summary = S.settlement(
        [charge("7", "S1"), charge("3", "S2"), charge("10", "other", cargo="9900002WFA")]
    )
    files = [monthly(), summary] if detail_first else [summary, monthly()]
    for content in files:
        _upload(service, content, store_id=S.STORE_A)
    [item] = _lines(session, fee_source="inbound")
    assert item.report_key == RK_1020 and item.bill_match == MATCH
    assert item.period_end.isoformat() == "2026-10-30"
    for content in files:
        _upload(service, content, store_id=S.STORE_A)
    rows = _lines(session, fee_source="settlement")
    assert len(rows) == 3
    assert {r.source_ref for r in rows if SUPERSEDED_BY_KEY in r.extra} == {"S1", "S2"}
    p = read(session, keys=[RK_1020]).items[0]
    assert p.report_amount == Decimal("-20.00")
    assert "inbound" in p.missing_sources
    _upload(service, S.inbound([], PERIOD), store_id=S.STORE_A)
    assert all(SUPERSEDED_BY_KEY not in r.extra for r in rows)
    assert item.missing_since


@pytest.mark.parametrize(
    "fees",
    [
        [charge("10", "different", cargo="9900002WFA")],
        [charge("7", "S1"), charge("3", "S2", "2026-10-23")],
        [charge("9.99", "S1")],
        [charge("10", "S1", "2026-09-25")],
    ],
)
def test_no_guess_for_missing_split_or_nonconserving_shipments(session, service, fees):
    _upload(service, S.settlement(fees), store_id=S.STORE_A)
    _upload(service, monthly(), store_id=S.STORE_A)
    [item] = _lines(session, fee_source="inbound")
    assert item.report_key is None and item.bill_match == PENDING
    assert all(SUPERSEDED_BY_KEY not in r.extra for r in _lines(session, fee_source="settlement"))


def test_late_bill_repairs_legacy_parent_and_allocation_and_refreshes_both_periods(
    session, service
):
    _upload(service, S.settlement([charge("10", "S1")]), store_id=S.STORE_A)
    _upload(service, monthly(), store_id=S.STORE_A)
    [item] = _lines(session, fee_source="inbound")
    [summary] = _lines(session, fee_source="settlement")
    assert item.report_key == RK_1020
    assert "inbound" not in read(session, keys=[RK_1020]).items[0].missing_sources
    service.adjust(
        item.id,
        kind="realloc",
        payload={"shares": [{"gtin": S.GTIN_1, "amount": "-10.00"}]},
        reason="test",
        actor="test",
        request_id=None,
    )
    [child] = session.scalars(
        select(WalmartWfsFeeLine).where(WalmartWfsFeeLine.parent_line_id == item.id)
    )
    enable(session)
    for r in [item, child]:
        r.report_key = RK_1103
        r.report_date = date(2026, 11, 3)
        r.bill_match = "old"
    _upload(
        service,
        S.settlement([charge("8", "unrelated", "2026-10-23", "9900002WFA")]),
        store_id=S.STORE_A,
    )
    other = next(r for r in _lines(session, fee_source="settlement") if r.source_ref == "unrelated")
    other.extra = {SUPERSEDED_BY_KEY: str(item.last_file_id)}
    summary.extra = {}
    session.flush()
    match_late_bills(session, S.STORE_A, {RK_1020})
    assert item.report_key == child.report_key == RK_1020
    assert summary.extra.get(SUPERSEDED_BY_KEY)
    assert SUPERSEDED_BY_KEY not in other.extra
    assert read(session, keys=[RK_1103]).items[0].report_amount == Decimal("-8")
    assert read(session, keys=[RK_1020]).items[0].report_rows == 1


def test_closed_source_cannot_move_and_edited_summary_cannot_be_hidden(
    session, service, monkeypatch
):
    from app.modules.wfs_fees.inbound_period import reconcile_inbound

    _upload(service, S.settlement([charge("10", "S1")]), store_id=S.STORE_A)
    [summary] = _lines(session, fee_source="settlement")
    summary.override_usd = Decimal("-9")
    session.flush()
    _upload(service, monthly(), store_id=S.STORE_A)
    [item] = _lines(session, fee_source="inbound")
    assert not item.report_key and SUPERSEDED_BY_KEY not in summary.extra
    summary.override_usd = None
    item.report_key = RK_1103
    item.report_date = date(2026, 11, 3)
    session.flush()
    monkeypatch.setattr(
        "app.modules.settlement_profit.order_review.calc.month_is_closed", lambda *a, **kw: True
    )
    reconcile_inbound(session, S.STORE_A, {RK_1020, RK_1103})
    assert item.report_key == RK_1103 and SUPERSEDED_BY_KEY not in summary.extra


def test_scoped_transport_import_checks_lingxing_and_settlement(session, service, monkeypatch):
    from app.core.api import ApiError
    from tests.modules.integration_sync import test_pmc_wfs_shipment_sync_postgresql as lx

    monkeypatch.setattr(lx, "ACCOUNT", "primary")
    lx.add_store(session, S.STORE_A, "ZZ0001-合成店铺", lx.MAPPED_SID)
    lx.bootstrap(session)
    monkeypatch.setattr(lx.LingxingWfsShipmentListSyncHandler, "_acquire_lock", lambda *_: True)
    lx.sync(session, lx.LingxingWfsShipmentListSyncHandler, [lx.ship_page([lx.cargo(S.CARGO)])])

    def check(data, allowed):
        return service.checked_upload_store(data, None, None, None, allowed)

    with pytest.raises(ApiError):
        check(monthly(), {S.STORE_A})
    _upload(service, S.settlement([charge("7", "S1"), charge("3", "S2")]), store_id=S.STORE_A)
    assert check(monthly(), {S.STORE_A}) == S.STORE_A
    for content, allowed in [(monthly("9"), {S.STORE_A}), (monthly(), {S.STORE_B})]:
        with pytest.raises(ApiError):
            check(content, allowed)
    _upload(service, monthly(), store_id=S.STORE_A, inbound_only=True)
    assert check(monthly(), {S.STORE_A}) == S.STORE_A
    assert _upload(service, monthly(), store_id=S.STORE_A, inbound_only=True).duplicate_of_file
    assert len(_lines(session, fee_source="inbound")) == 1


def test_recover_unassigned_does_not_move_existing_or_other_period(session, service):
    _upload(
        service,
        S.settlement([charge("7", "S1"), charge("3", "S2", day="2026-10-23")]),
        store_id=S.STORE_A,
    )
    lines = _lines(session, fee_source="settlement")
    for row in lines:
        row.report_key = row.report_date = None
    session.flush()
    match_late_bills(session, S.STORE_A, {RK_1020}, recover_unassigned=True)
    assert {r.transaction_date.day: r.report_key for r in lines} == {9: RK_1020, 23: None}
    match_late_bills(session, S.STORE_A, {RK_1020}, recover_unassigned=True)
    assert {r.transaction_date.day: r.report_key for r in lines} == {9: RK_1020, 23: None}
