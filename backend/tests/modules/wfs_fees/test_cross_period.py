from decimal import Decimal

import pytest
from sqlalchemy import select

from app.modules.walmart_bills.models import WalmartBillLine
from app.modules.wfs_fees.cross_period import RC, annotate_cross_period
from app.modules.wfs_fees.models import WalmartWfsFeeLine
from tests.modules.wfs_fees import synth as S
from tests.modules.wfs_fees.test_inbound_period import charge, monthly
from tests.modules.wfs_fees.test_period_read import read
from tests.modules.wfs_fees.test_postgresql import RK_1020, RK_1103, _lines, _upload
from tests.modules.wfs_fees.test_postgresql import service as service
from tests.modules.wfs_fees.test_postgresql import session as session


def disposal(session, service, order="unique", amount="0.55"):
    row = session.scalar(
        select(WalmartBillLine).where(
            WalmartBillLine.transaction_description == "WFS Returned Item Disposal Fee"
        )
    )
    row.customer_order_no = "unique"
    row.partner_gtin = "0" + S.GTIN_1
    item = S.fee(RC, "2026-10-23", amount, ref="rc", gtin=S.GTIN_1)
    item["Order ID"] = order
    _upload(service, S.settlement([item]), store_id=S.STORE_A)


def test_combined_proof_same_when_filtered_and_never_rebooks(session, service):
    disposal(session, service)
    _upload(service, monthly(), store_id=S.STORE_A)
    _upload(
        service,
        S.settlement([charge("7", "a"), charge("3", "b", "2026-10-23")]),
        store_id=S.STORE_A,
    )
    items = read(session, keys=[RK_1020, RK_1103]).items
    assert len(items) == 2
    for item in items:
        before = item.model_dump(exclude={"cross_period"})
        annotate_cross_period(session, [item])
        assert before == item.model_dump(exclude={"cross_period"})
        rc, shipping = item.cross_period
        assert rc.kind == "disposal" and rc.total == Decimal("-0.55")
        assert rc.bill_date.isoformat() == "2026-10-20"
        assert rc.settlement_date.isoformat() == "2026-11-03"
        assert shipping.kind == "inbound" and shipping.total == -10
        assert [p.amount for p in shipping.shares] == [-7, -3]
        assert sum(p.amount for p in shipping.shares) == shipping.total
    annotate_cross_period(session, items)
    assert items[0].cross_period == items[1].cross_period
    assert not session.dirty
    assert _lines(session, fee_source="inbound")[0].report_key is None


@pytest.mark.parametrize("order,amount", [("other", "0.55"), ("unique", "0.54"), ("", "0.55")])
def test_unproven_disposal_is_not_associated(session, service, order, amount):
    disposal(session, service, order, amount)
    items = read(session).items
    annotate_cross_period(session, items)
    assert not any(i.cross_period for i in items)


@pytest.mark.parametrize("problem", ["edited", "overlap", "different-store", "withdrawn", "short"])
def test_unsafe_shipment_stays_unexplained(session, service, problem):
    _upload(service, monthly("9.99" if problem == "short" else "10"), store_id=S.STORE_A)
    _upload(
        service,
        S.settlement([charge("7", "a"), charge("3", "b", "2026-10-23")]),
        store_id=S.STORE_A,
    )
    (detail,) = _lines(session, fee_source="inbound")
    if problem == "edited":
        detail.override_usd = detail.amount_usd
    if problem == "different-store":
        detail.store_id = "123456"
    if problem == "withdrawn":
        detail.missing_since = detail.created_at
    if problem == "overlap":
        from sqlalchemy import inspect

        fields = {
            c.key: getattr(detail, c.key)
            for c in inspect(WalmartWfsFeeLine).columns
            if c.key not in {"id", "line_key"}
        }
        session.add(WalmartWfsFeeLine(**fields, line_key="overlap"))
    session.flush()
    items = read(session).items
    annotate_cross_period(session, items)
    assert not any(i.cross_period for i in items)
