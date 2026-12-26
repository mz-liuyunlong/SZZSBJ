from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace as N
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.modules.base_data_linkage import plan, release_policy
from app.modules.warehouse_wfs import operating_rates as rates
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.settlement_repository import WfsSettlementRepository


@pytest.mark.parametrize(
    "case",
    [
        "high",
        "normal",
        "legacy",
        "review",
        "future",
        "scope",
        "backtest",
        "missing_date",
        "wrong_fee",
        "wrong_units",
        "missing_order",
        "low",
        "wrong_day_base",
        "wrong_amount",
        "missing_price",
        "wrong_store",
    ],
)
def test_history_expiry(monkeypatch, case):
    sale = date(2026, 10, 20)
    settled = sale + timedelta(days=3)

    c = N(
        id=uuid4(),
        source_account_ref="a",
        store_id="s",
        window_start=sale,
        window_end=settled,
        finished_at=settled,
        collection_status="verified",
        wfs_scope_status="verified_wfs",
    )

    base = D("4.95")
    fee = base if case == "normal" else D("7.34")
    diff = fee - base

    e = N(
        id=uuid4(),
        collection_id=c.id,
        source_account_ref="a",
        store_id="s",
        item_id="i",
        msku="m",
        fee_scope_status="verified_wfs",
        is_backtest=False,
        evidence_status="STALE",
        actual_unit_fee=fee,
        standard_unit_fee=base,
        sample_units=D(2),
        sample_orders=1,
        mode_count=1,
        unit_fee_diff=diff,
        theoretical_overcharge=2 * diff,
        net_sample_difference=2 * diff,
        standard_fee_source="product_management_default_unconfirmed",
        latest_settlement_date=settled,
        business_as_of_date=settled + timedelta(days=60),
        rule_version="walmart_wfs_low_price_v1:v1",
    )

    changes = {
        "review": dict(evidence_status="REVIEW_REQUIRED"),
        "future": dict(business_as_of_date=sale),
        "scope": dict(fee_scope_status="unverified"),
        "backtest": dict(is_backtest=True),
        "missing_date": dict(latest_settlement_date=None),
        "wrong_fee": dict(actual_unit_fee=D(100)),
        "wrong_units": dict(sample_units=D(20)),
        "wrong_store": dict(store_id="other"),
        "legacy": dict(rule_version="sku-pricing-defaults-v1"),
    }

    vars(e).update(changes.get(case, {}))

    retail = None if case == "missing_price" else D("9.99" if case == "low" else "10")

    row = SettlementFeeRow(
        "a",
        "s",
        "m",
        "n",
        D(2),
        D(0),
        fee * 2,
        settled.isoformat(),
        "line",
        "verified_wfs",
        retail,
    )

    o = N(
        qty=D(2),
        day=sale,
        settlement_date=settled,
        actual_fee_amount=D(99) if case == "wrong_amount" else fee * 2,
    )

    db = Mock()
    db.scalar.return_value = c
    db.scalars.return_value = [e]

    db.execute.return_value = [
        (
            "i",
            "m",
            sale,
            D(1) if case == "wrong_day_base" else base,
        )
    ]

    monkeypatch.setattr(
        release_policy,
        "allow_wfs_period_write",
        lambda: True,
    )

    monkeypatch.setattr(
        WfsSettlementRepository,
        "list_rows",
        lambda *a, **kw: (row,),
    )

    orders = {} if case == "missing_order" else {("i", "m", "n"): o}

    monkeypatch.setattr(
        rates,
        "matched_orders",
        lambda *a: orders,
    )

    saved = []

    monkeypatch.setattr(
        rates,
        "save_batch",
        lambda *args: saved.extend(args[-1]) or len(saved),
    )

    result = plan.restore_collection(db, "a", c.id)

    if case in ("high", "normal", "legacy"):
        assert result == (1, 0)
        assert saved[0]["sale_date"] == sale.isoformat()
        assert D(saved[0]["value"]) == fee
        assert saved[0]["evidence"] == str(e.id)
        assert e.evidence_status == "STALE"
    else:
        assert result == (0, 1)
        assert not saved
