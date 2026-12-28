import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.integration_sync.models import IntegrationSyncAnomaly, IntegrationSyncAnomalyAudit
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.settlement_repository import (
    V2_ORDER_REVIEW_CODE,
    WfsSettlementPersistenceError,
    WfsSettlementRepository,
)
from app.modules.warehouse_wfs.settlement_v2 import WfsV2Order, WfsV2OrderReview


def settlement_row() -> SettlementFeeRow:
    return SettlementFeeRow(
        source_account_ref="account-a",
        store_id="store-a",
        msku="SKU-A",
        platform_order_no="order-a",
        sales_num=Decimal("1"),
        platform_logistics_amount=Decimal("0"),
        wfs_shipment_fee_amount=Decimal("-6.95"),
        settlement_date="2026-10-10",
        source_line_ref="store-a:source-a:1",
    )


def test_upsert_is_idempotent_only_for_the_same_source_identity() -> None:
    session = MagicMock()
    listing_result = MagicMock()
    listing_result.all.return_value = [("account-a", "store-a", "SKU-A", "item-a")]
    upsert_result = MagicMock()
    upsert_result.scalars.return_value.all.return_value = [uuid4()]
    session.execute.side_effect = [listing_result, upsert_result]

    written = WfsSettlementRepository(session).upsert_rows(
        (settlement_row(),),
        raw_request_ref_id=uuid4(),
        collection_id=uuid4(),
        observed_at=datetime(2026, 10, 18, tzinfo=UTC),
    )

    assert written == 1
    statement = session.execute.call_args_list[1].args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (source_account_ref, source_line_ref) DO UPDATE" in sql
    assert "actual_fee_amount" in sql
    assert "fact_walmart_wfs_fee_actual.store_id = excluded.store_id" in sql
    assert "fact_walmart_wfs_fee_actual.item_id = excluded.item_id" in sql
    assert "fact_walmart_wfs_fee_actual.msku = excluded.msku" in sql
    assert "RETURNING fact_walmart_wfs_fee_actual.id" in sql


def test_source_line_identity_conflict_fails_closed() -> None:
    session = MagicMock()
    listing_result = MagicMock()
    listing_result.all.return_value = [("account-a", "store-a", "SKU-A", "item-a")]
    upsert_result = MagicMock()
    upsert_result.scalars.return_value.all.return_value = []
    session.execute.side_effect = [listing_result, upsert_result]

    with pytest.raises(
        WfsSettlementPersistenceError,
        match="WFS_SETTLEMENT_SOURCE_IDENTITY_CONFLICT",
    ):
        WfsSettlementRepository(session).upsert_rows(
            (settlement_row(),),
            raw_request_ref_id=uuid4(),
            collection_id=uuid4(),
        )


def test_ambiguous_listing_identity_is_never_persisted() -> None:
    session = MagicMock()
    listing_result = MagicMock()
    listing_result.all.return_value = [
        ("account-a", "store-a", "SKU-A", "item-a"),
        ("account-a", "store-a", "SKU-A", "item-b"),
    ]
    session.execute.return_value = listing_result

    with pytest.raises(
        WfsSettlementPersistenceError,
        match="WFS_SETTLEMENT_IDENTITY_UNRESOLVED",
    ):
        WfsSettlementRepository(session).upsert_rows(
            (settlement_row(),),
            raw_request_ref_id=uuid4(),
            collection_id=uuid4(),
        )

    assert session.execute.call_count == 1


def test_duplicate_source_identity_in_one_batch_fails_before_database() -> None:
    session = MagicMock()

    with pytest.raises(
        WfsSettlementPersistenceError,
        match="WFS_SETTLEMENT_DUPLICATE_SOURCE_IDENTITY",
    ):
        WfsSettlementRepository(session).upsert_rows(
            (settlement_row(), settlement_row()),
            raw_request_ref_id=uuid4(),
            collection_id=uuid4(),
        )

    session.execute.assert_not_called()


def test_large_batch_uses_one_listing_read_and_one_upsert() -> None:
    session = MagicMock()
    rows = tuple(
        SettlementFeeRow(
            source_account_ref="account-a",
            store_id="store-a",
            msku=f"SKU-{index}",
            platform_order_no=f"order-{index}",
            sales_num=Decimal("1"),
            platform_logistics_amount=Decimal("0"),
            wfs_shipment_fee_amount=Decimal("-6.95"),
            settlement_date="2026-10-10",
            source_line_ref=f"store-a:source-{index}:1",
        )
        for index in range(1_000)
    )
    listing_result = MagicMock()
    listing_result.all.return_value = [
        ("account-a", "store-a", f"SKU-{index}", f"item-{index}") for index in range(1_000)
    ]
    upsert_result = MagicMock()
    upsert_result.scalars.return_value.all.return_value = [uuid4() for _ in rows]
    session.execute.side_effect = [listing_result, upsert_result]

    written = WfsSettlementRepository(session).upsert_rows(
        rows,
        raw_request_ref_id=uuid4(),
        collection_id=uuid4(),
    )

    assert written == 1_000
    assert session.execute.call_count == 2


def test_collection_records_explicit_verified_wfs_scope() -> None:
    session = MagicMock()
    collection = WfsSettlementRepository(session).create_collection(
        run_id=uuid4(),
        source_account_ref="account-a",
        store_id="store-a",
        start_date=date(2026, 9, 1),
        end_date=date(2026, 10, 17),
        wfs_scope_status="verified_wfs",
    )

    assert collection.wfs_scope_status == "verified_wfs"
    assert collection.missing_store_count == 0


def test_collection_rejects_unknown_fee_scope() -> None:
    with pytest.raises(WfsSettlementPersistenceError, match="WFS_SETTLEMENT_SCOPE_INVALID"):
        WfsSettlementRepository(MagicMock()).create_collection(
            run_id=uuid4(),
            source_account_ref="account-a",
            store_id="store-a",
            start_date=date(2026, 9, 1),
            end_date=date(2026, 10, 17),
            wfs_scope_status="guessed",
        )


def test_collection_with_unknown_store_row_cannot_be_verified() -> None:
    session = MagicMock()
    session.scalar.return_value = 1
    collection = WfsSettlementRepository(session).create_collection(
        run_id=uuid4(),
        source_account_ref="account-a",
        store_id="store-a",
        start_date=date(2026, 9, 1),
        end_date=date(2026, 10, 17),
        wfs_scope_status="verified_wfs",
    )

    with pytest.raises(WfsSettlementPersistenceError, match="WFS_COLLECTION_INCOMPLETE"):
        WfsSettlementRepository(session).finalize_collection(
            collection,
            expected_total=2,
            captured_count=2,
            accepted_count=1,
            business_excluded_count=0,
            invalid_count=0,
            missing_store_count=1,
            duplicate_count=0,
            missing_identity_count=0,
            latest_settlement_date=date(2026, 10, 17),
        )

    assert collection.collection_status == "partial"
    assert collection.error_code == "SYNC_WFS_COLLECTION_INCOMPLETE"


def test_partial_v2_preserves_facts_but_excludes_affected_msku() -> None:
    session = MagicMock()
    repository = WfsSettlementRepository(session)
    collection = repository.create_collection(
        run_id=uuid4(),
        source_account_ref="account-a",
        store_id="store-a",
        start_date=date(2026, 10, 1),
        end_date=date(2026, 10, 17),
        wfs_scope_status="verified_wfs",
    )
    proof = SimpleNamespace(
        safe_details={
            "collection_id": str(collection.id),
            "store_id": collection.store_id,
            "review_count": 1,
            "isolated_mskus": ["SKU-B"],
        }
    )
    session.scalar.return_value = 2
    session.scalars.return_value.all.return_value = [proof]
    repository.finalize_collection(
        collection,
        expected_total=6,
        captured_count=6,
        accepted_count=2,
        business_excluded_count=3,
        invalid_count=1,
        missing_store_count=0,
        duplicate_count=0,
        missing_identity_count=0,
        latest_settlement_date=date(2026, 10, 10),
        allow_v2_order_reviews=True,
    )
    assert collection.collection_status == "partial"
    assert collection.error_code == V2_ORDER_REVIEW_CODE
    assert collection.verified_count == 2
    facts = [
        SimpleNamespace(
            id=uuid4(),
            source_account_ref="account-a",
            store_id="store-a",
            msku=sku,
            item_id="item-" + sku,
            collection_id=collection.id,
            currency_code="USD",
            source_type="lingxing_profit_order_v2",
            raw_request_ref_id=uuid4(),
            platform_order_no=sku,
            sales_num=Decimal("10"),
            platform_logistics_amount=Decimal("0"),
            actual_fee_amount=Decimal("69.50"),
            settlement_date=date(2026, 10, 10),
            source_line_ref=sku,
        )
        for sku in ("SKU-A", "SKU-B")
    ]
    session.get.return_value = collection
    session.scalars.return_value.all.side_effect = [[proof], facts]
    rows = repository.list_rows(
        source_account_ref="account-a",
        store_id="store-a",
        start_date=date(2026, 10, 1),
        end_date=date(2026, 10, 17),
        collection_id=collection.id,
    )
    assert [entry.msku for entry in rows] == ["SKU-A"]


def test_partial_v2_without_isolation_proof_fails_closed() -> None:
    session = MagicMock()
    repository = WfsSettlementRepository(session)
    collection = repository.create_collection(
        run_id=uuid4(),
        source_account_ref="account-a",
        store_id="store-a",
        start_date=date(2026, 10, 1),
        end_date=date(2026, 10, 17),
    )
    session.scalar.return_value = 1
    session.scalars.return_value.all.return_value = []
    with pytest.raises(WfsSettlementPersistenceError, match="ISOLATION_PROOF_MISSING"):
        repository.finalize_collection(
            collection,
            expected_total=3,
            captured_count=3,
            accepted_count=1,
            business_excluded_count=1,
            invalid_count=1,
            missing_store_count=0,
            duplicate_count=0,
            missing_identity_count=0,
            latest_settlement_date=date(2026, 10, 10),
            allow_v2_order_reviews=True,
        )


def _review_fixture():
    session = MagicMock()
    repository = WfsSettlementRepository(session)
    collection = repository.create_collection(
        run_id=uuid4(),
        source_account_ref="account-a",
        store_id="store-a",
        start_date=date(2026, 11, 25),
        end_date=date(2026, 11, 26),
    )
    review = WfsV2OrderReview(
        store_id="store-a",
        platform_order_no="order-a",
        msku="SKU-A",
        reason="boundary_fee",
        fee_source_ids=("fee-a",),
        settlement_date=date(2026, 11, 25),
    )
    entry = IntegrationSyncAnomaly(
        id=uuid4(),
        run_id=uuid4(),
        source_account_ref="account-a",
        interface_key="wfsProfitOrder",
        error_code=V2_ORDER_REVIEW_CODE,
        store_id="store-a",
        business_date=review.settlement_date,
        subject_key=hashlib.sha256(
            json.dumps(["store-a", "order-a", "SKU-A"], ensure_ascii=False).encode()
        ).hexdigest(),
        platform_order_no="order-a",
        msku="SKU-A",
        details={"reason": "missing_sales", "fee_source_ids": ["fee-a"]},
        status="pending",
        occurrence_count=1,
    )
    session.scalars.return_value.all.return_value = [entry]
    session.add.reset_mock()
    return session, repository, collection, review, entry


def test_review_recurrence_refreshes_reason_and_reopens_with_audit() -> None:
    session, repository, collection, review, entry = _review_fixture()
    entry.status = "resolved"
    entry.resolved_at = datetime(2026, 11, 26, tzinfo=UTC)

    repository.reconcile_v2_order_reviews(collection, reviews=[review], accepted_orders=[])

    assert entry.status == "pending"
    assert entry.resolved_at is None
    assert entry.run_id == collection.run_id
    assert entry.occurrence_count == 2
    assert entry.details == {
        "reason": "boundary_fee",
        "fee_source_ids": ["fee-a"],
        "collection_id": str(collection.id),
    }
    audit = session.add.call_args.args[0]
    assert isinstance(audit, IntegrationSyncAnomalyAudit)
    assert (audit.from_status, audit.to_status) == ("resolved", "pending")


@pytest.mark.parametrize("fee_ids", [(), ("different-fee",), ("fee-a", "fee-b")])
def test_review_resolves_only_when_original_fee_is_matched(fee_ids: tuple[str, ...]) -> None:
    session, repository, collection, review, entry = _review_fixture()
    accepted = (
        [
            WfsV2Order(
                store_id=review.store_id,
                msku=review.msku,
                platform_order_no=review.platform_order_no,
                currency="USD",
                sales_units=Decimal("2"),
                actual_fee=Decimal("13.90"),
                sale_source_id="sale-a",
                fee_source_ids=fee_ids,
                settlement_date=review.settlement_date,
            )
        ]
        if fee_ids
        else []
    )

    repository.reconcile_v2_order_reviews(collection, reviews=[], accepted_orders=accepted)

    if "fee-a" not in fee_ids:
        assert entry.status == "pending"
        session.add.assert_not_called()
    else:
        assert entry.status == "resolved"
        assert entry.resolved_at is not None
        assert entry.details["resolution_collection_id"] == str(collection.id)
        assert entry.details["resolution_fee_source_ids"] == list(fee_ids)
        audit = session.add.call_args.args[0]
        assert isinstance(audit, IntegrationSyncAnomalyAudit)
        assert (audit.from_status, audit.to_status) == ("pending", "resolved")


def test_new_review_is_created_without_mutating_old_isolation_events() -> None:
    session, repository, collection, review, _entry = _review_fixture()
    session.scalars.return_value.all.return_value = []

    repository.reconcile_v2_order_reviews(collection, reviews=[review], accepted_orders=[])

    entry = session.add.call_args.args[0]
    assert isinstance(entry, IntegrationSyncAnomaly)
    assert entry.status == "pending"
    assert entry.occurrence_count == 1
    assert entry.details["collection_id"] == str(collection.id)
    assert entry.platform_order_no == review.platform_order_no
