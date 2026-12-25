from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

import tests.modules.wfs_fees.synth as S
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.wfs_fees import period_read as periods
from app.modules.wfs_fees.router import READ_PERMISSION
from tests.modules.wfs_fees.test_postgresql import (
    RK_1020,
    RK_1103,
    _bill_lines,
    _upload,
)
from tests.modules.wfs_fees.test_postgresql import (
    service as service,
)
from tests.modules.wfs_fees.test_postgresql import (
    session as session,
)

URL = "/api/finance/wfs-fees/periods/reconciliation"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("0", "matched"),
        ("0.01", "matched"),
        ("0.0149", "matched"),
        ("0.0150", "diff"),
        ("0.02", "diff"),
    ],
)
def test_boundary(value, expected):
    for sign in (-1, 1):
        result = periods.compare(Decimal(0), Decimal(value) * sign, 1, 1)
        assert result.status == expected


def read(db, **kwargs):
    return periods.read_periods(
        db,
        stores=[S.STORE_A],
        keys=kwargs.pop("keys", []),
        month=None,
        status=None,
        page=1,
        page_size=50,
        **kwargs,
    )


def test_total_not_category_or_delivery(service, session):
    _bill_lines(
        session,
        RK_1020,
        [("WFS FulfillmentFee", "2026-10-09", "-8"), ("WFS Fulfillment fee", "2026-10-09", "-9")],
    )
    _upload(
        service,
        S.settlement(
            [
                S.fee("LostInventory", "2026-10-07", "-20.57", gtin=S.GTIN_1, ref="one"),
                S.fee("RC_InventoryDisposalFee", "2026-10-07", "-0.45", gtin=S.GTIN_2, ref="two"),
            ]
        ),
        store_id=S.STORE_A,
    )
    result = read(session)
    assert result.total == 2
    missing, item = result.items
    assert missing.report_key == RK_1103 and missing.delta is None
    assert missing.status == "bill_only" and missing.report_amount is None
    assert item.bill_amount == item.report_amount == Decimal("21.02")
    assert item.differences == 2 and item.status == "matched"
    assert {c.delta for c in item.categories} == {Decimal(1), Decimal(-1)}


def test_missing_special_report_and_unassigned(service, session):
    _bill_lines(session, RK_1103, [("WFS StorageFee", "2026-10-23", "-12.40")])
    _upload(
        service,
        S.settlement(
            [
                S.fee("StorageFee", "2026-10-23", "12.40", ref="store"),
                S.fee("LostInventory", "2026-10-21", "-6.27", gtin=S.GTIN_1, ref="lost"),
                S.fee("LostInventory", "2026-12-01", "-4", gtin=S.GTIN_1, ref="later"),
            ]
        ),
        store_id=S.STORE_A,
    )
    item = read(session, keys=[RK_1103]).items[0]
    assert item.delta == 0 and item.status == "missing_report"
    assert item.missing_sources == ["storage"]
    extra = read(session).items[-1]
    assert extra.status == "unassigned" and extra.report_amount == 4 and extra.delta is None


def test_scope_fields_and_envelope(session, service, monkeypatch):
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: session
    actor = Principal(user_id="42", permissions=frozenset({READ_PERMISSION}))
    app.dependency_overrides[get_optional_principal] = lambda: actor
    client = TestClient(app)
    assert client.get(URL).status_code == 403
    actor = Principal(user_id="42", permissions=frozenset({READ_PERMISSION, periods.AMOUNTS}))
    monkeypatch.setattr(
        periods.RbacRepository,
        "resolve_user_data_scope",
        lambda *a, **k: {"primary"} if k["scope_type"] == "source_account" else {S.STORE_A},
    )
    assert client.get(URL, params={"store_id": "999999"}).status_code == 403
    res = client.get(URL, params={"month": "2026-10", "page_size": 1})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["request_id"] and body["meta"]["source_tables"] == periods.TABLES
    assert body["data"]["total"] == 2
    assert body["data"]["items"][0]["bill_month"] == "2026-10"
    assert body["data"]["items"][0]["report_date"] == "2026-11-03"
    res = client.get(URL, params={"period": f"{S.STORE_A}|{RK_1020}"})
    body = res.json()
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["bill_amount"] == "21.0200"
    assert client.get(URL, params={"page_size": 101}).status_code == 422


def test_restock_is_wfs_excluding_delivery(service, session):
    _bill_lines(session, RK_1020, [("Walmart Fault Return Restocked", "2026-10-09", "-4.33")])
    item = read(session, keys=[RK_1020]).items[0]
    assert item.bill_amount == Decimal("16.69")
    assert any(c.fee_type == "WFSWalmartFaultReturnRestockedFee" for c in item.categories)
