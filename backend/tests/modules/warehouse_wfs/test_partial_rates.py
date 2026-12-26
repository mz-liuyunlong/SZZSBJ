from datetime import UTC, datetime
from decimal import Decimal as D
from types import SimpleNamespace as N
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.modules.base_data_linkage import plan, release_policy
from app.modules.warehouse_wfs import automation_service as live
from app.modules.warehouse_wfs import operating_rates as rates
from app.modules.warehouse_wfs import settlement_repository as repo
from app.modules.warehouse_wfs.anomaly_detection import WfsStandardFee


@pytest.mark.parametrize("fee", ["4.95", "7.34"])
def test_partial_both_paths(monkeypatch, fee):
    # Synthetic statement membership for this isolated test only.
    # These fixture days belong to separate bills. Cross-day voting under a
    # single real period key has a separate regression in test_billing_mode.
    from decimal import Decimal as BillDecimal

    from app.modules.warehouse_wfs import billing_mode as bill_logic

    def _fixture_ledger(db, account, store, seeds, origin):
        dates = sorted({r["sale_date"] for r in seeds})
        periods = {d: f"fixture-bill-{i}" for i, d in enumerate(dates)}
        return {
            bill_logic.identity(r): (periods[r["sale_date"]], BillDecimal(r["_qty"])) for r in seeds
        }, []

    monkeypatch.setattr(bill_logic, "load_bill_inputs", _fixture_ledger)
    now = datetime(2026, 12, 11, tzinfo=UTC)
    day = now.date()
    db = Mock()

    c = N(
        id=uuid4(),
        run_id=uuid4(),
        source_account_ref="a",
        store_id="s",
        window_start=day,
        window_end=day,
        finished_at=now,
        collection_status="partial",
        error_code=repo.V2_ORDER_REVIEW_CODE,
        wfs_scope_status="verified_wfs",
        expected_total=3,
        captured_count=3,
        accepted_count=2,
        verified_count=2,
        invalid_count=1,
        duplicate_count=0,
        missing_store_count=0,
        missing_identity_count=0,
        business_excluded_count=0,
    )

    db.get.return_value = db.scalar.return_value = c

    proof = N(
        safe_details=dict(
            store_id="s",
            review_count=1,
            isolated_mskus=[" BAD "],
        )
    )

    facts = [
        N(
            id=uuid4(),
            source_account_ref="a",
            store_id="s",
            msku=k,
            platform_order_no=k,
            sales_num=1,
            platform_logistics_amount=0,
            actual_fee_amount=D(fee),
            settlement_date=day,
            source_line_ref=k,
            currency_code="USD",
            source_type="lingxing_profit_order_v2",
        )
        for k in ("BAD", "GOOD")
    ]

    monkeypatch.setattr(
        repo,
        "settlement_prices",
        lambda *a, **kw: {f.id: D("15") for f in facts},
    )

    monkeypatch.setattr(
        release_policy,
        "allow_wfs_period_write",
        lambda: True,
    )

    saved = []

    monkeypatch.setattr(
        rates,
        "save_batch",
        lambda db, ac, st, rows: saved.extend(rows) or len(rows),
    )

    order = N(
        day=day,
        qty=1,
        settlement_date=day,
        actual_fee_amount=D(fee),
    )

    monkeypatch.setattr(
        rates,
        "matched_orders",
        lambda *a: {("i", k, k): order for k in ("BAD", "GOOD")},
    )

    db.execute.return_value.all.return_value = [("GOOD", "i"), ("BAD", "i")]

    std = WfsStandardFee(
        "a",
        "s",
        "GOOD",
        D("4.95"),
        "test",
        "v1",
        low_price_surcharge_applicable=True,
    )

    monkeypatch.setattr(
        live,
        "read_product_management_wfs_fees",
        lambda *a, **kw: {("a", "s", "i", "GOOD"): std},
    )

    monkeypatch.setattr(
        live,
        "read_walmart_lifetime_sales_batch",
        lambda *a, **kw: {},
    )

    monkeypatch.setattr(
        live,
        "record_wfs_detection_evidence",
        lambda *a, **kw: uuid4(),
    )

    monkeypatch.setattr(
        live,
        "create_wfs_case",
        lambda *a, **kw: N(case_id=None, action="dry_run"),
    )

    settings = N(
        wfs_detect_min_sample_units=1,
        wfs_detect_max_stale_days=14,
        wfs_auto_detect_enabled=False,
        wfs_auto_case_create_enabled=False,
    )

    db.scalars.side_effect = [
        Mock(all=lambda rows=rows: rows) for rows in ([proof], facts, [proof])
    ]

    result = live.detect_store_from_persisted_evidence(
        db,
        settings=settings,
        source_account_ref="a",
        store_id="s",
        start_date=day,
        end_date=day,
        persist_evidence=True,
        detection_executed_at=now,
    )

    assert result.scanned_skus == 1

    assert [(x["sku"], D(x["value"])) for x in saved] == [("GOOD", D(fee))]

    saved.clear()

    status = "NO_OVERCHARGE" if fee == "4.95" else "OVERCHARGE_CANDIDATE"

    evidence = [
        N(
            id=uuid4(),
            item_id="i",
            msku=k,
            fee_scope_status="verified_wfs",
            evidence_status=status,
            standard_unit_fee=D("4.95"),
            business_as_of_date=day,
        )
        for k in ("BAD", "GOOD")
    ]

    db.scalars.side_effect = [
        Mock(all=lambda: [proof]),
        Mock(all=lambda: facts),
        evidence,
    ]

    assert plan.restore_collection(db, "a", c.id) == (1, 1)
    assert [x["sku"] for x in saved] == ["GOOD"]

    saved.clear()

    for events in ([], [proof, proof]):
        db.scalars.side_effect = [Mock(all=lambda events=events: events)]
        with pytest.raises(ValueError, match="ISOLATION_PROOF_MISSING"):
            plan.restore_collection(db, "a", c.id)

    db.scalars.side_effect = [
        Mock(all=lambda: [proof]),
        Mock(all=lambda: facts[:1]),
    ]

    with pytest.raises(ValueError, match="FACT_COUNT_MISMATCH"):
        plan.restore_collection(db, "a", c.id)

    c.captured_count = 2

    with pytest.raises(ValueError, match="COLLECTION_NOT_VERIFIED"):
        plan.restore_collection(db, "a", c.id)

    c.captured_count = 3
    c.wfs_scope_status = "unverified"

    assert not repo.rate_batch_candidate(c)

    c.wfs_scope_status = "verified_wfs"
    c.error_code = "SYNC_WFS_COLLECTION_INCOMPLETE"

    assert not repo.rate_batch_candidate(c)
    assert not saved
