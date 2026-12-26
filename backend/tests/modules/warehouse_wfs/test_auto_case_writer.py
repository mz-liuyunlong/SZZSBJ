from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.warehouse_wfs.anomaly_detection import WfsAnomalyCandidate
from app.modules.warehouse_wfs.auto_case_writer import (
    WfsCaseWriteError,
    build_wfs_case_insert,
    create_wfs_case,
    record_wfs_detection_evidence,
)


def candidate():
    return WfsAnomalyCandidate(
        source_account_ref="primary",
        store_id="test-store",
        msku="MOCK115-1A",
        actual_unit_fee=Decimal("6.95"),
        standard_unit_fee=Decimal("6.55"),
        unit_overcharge=Decimal("0.40"),
        sample_units=Decimal("62"),
        sample_orders=54,
        estimated_sample_overcharge=Decimal("24.80"),
        standard_source="product_management_live",
        rule_version="current",
        mode_count=32,
        historical_units=Decimal("87"),
        sales_start_date=date(2026, 7, 3),
        sales_end_date=date(2026, 9, 22),
        legacy_estimated_overcharge=Decimal("34.80"),
        theoretical_overcharge=Decimal("15.20"),
        net_sample_difference=Decimal("0.99"),
        evidence_status="OVERCHARGE_CANDIDATE",
        case_eligible=True,
    )


def test_insert_only_with_unique_identity():
    statement = build_wfs_case_insert(
        item_id="20500114893",
        candidate=candidate(),
    )
    sql = str(statement.compile(dialect=postgresql.dialect()))

    assert "ON CONFLICT" in sql
    assert "DO NOTHING" in sql
    assert "DO UPDATE" not in sql
    assert "RETURNING" in sql


def test_case_values_protect_claim_and_history():
    statement = build_wfs_case_insert(
        item_id="20500114893",
        candidate=candidate(),
    )
    values = {column.key: value.value for column, value in statement._values.items()}

    assert values["source_kind"] == "future_lingxing_profit_order"
    assert values["status"] == "pending_confirm"
    assert values["manual_unit_fee"] == Decimal("6.55")
    assert values["actual_unit_fee"] == Decimal("6.95")
    assert values["unit_fee_diff"] == Decimal("0.40")
    assert values["affected_units"] == 87
    assert values["estimated_recover_amount"] == Decimal("34.80")
    assert values["affected_sales_start_date"] == date(2026, 7, 3)
    assert values["affected_sales_end_date"] == date(2026, 9, 22)
    assert values["theoretical_overcharge_amount"] == Decimal("15.20")
    assert values["net_sample_difference_amount"] == Decimal("0.99")
    assert values["claim_amount"] is None


def test_dry_run_reads_existing_identity_but_never_writes():
    session = MagicMock()
    session.scalar.return_value = None
    result = create_wfs_case(
        session,
        item_id="20500114893",
        candidate=candidate(),
    )
    assert result.action == "dry_run"
    session.scalar.assert_called_once()
    session.execute.assert_not_called()
    session.commit.assert_not_called()
    session.flush.assert_not_called()


def test_execute_true_still_blocked():
    session = MagicMock()
    session.scalar.return_value = None
    with pytest.raises(
        WfsCaseWriteError,
        match="WFS_CASE_EXECUTION_NOT_ENABLED",
    ):
        create_wfs_case(
            session,
            item_id="20500114893",
            candidate=candidate(),
            execute=True,
        )
    session.execute.assert_not_called()


def test_execute_inserts_without_commit_when_both_gates_are_enabled():
    session = MagicMock()
    session.scalar.return_value = None
    session.execute.return_value.scalar_one_or_none.return_value = "case-id"

    result = create_wfs_case(
        session,
        item_id="20500114893",
        candidate=candidate(),
        execute=True,
        detect_enabled=True,
        case_create_enabled=True,
    )

    assert result.action == "created"
    assert result.case_id == "case-id"
    read, write = session.execute.call_args_list
    assert "dim_walmart_listings" in str(read.args[0])
    assert write.args[0].is_insert
    session.commit.assert_not_called()


def test_existing_case_is_never_updated():
    session = MagicMock()
    session.scalar.return_value = None
    session.execute.return_value.scalar_one_or_none.return_value = None

    result = create_wfs_case(
        session,
        item_id="20500114893",
        candidate=candidate(),
        execute=True,
        detect_enabled=True,
        case_create_enabled=True,
    )

    assert result.action == "already_exists"


def test_dry_run_reports_existing_case_without_writing():
    session = MagicMock()
    session.scalar.return_value = "existing-case-id"

    result = create_wfs_case(
        session,
        item_id="20500114893",
        candidate=candidate(),
    )

    assert result.action == "already_exists"
    assert result.case_id == "existing-case-id"
    session.execute.assert_not_called()


def test_missing_item_id_rejected():
    with pytest.raises(WfsCaseWriteError):
        build_wfs_case_insert(item_id="", candidate=candidate())


def test_detection_evidence_is_append_only_and_contains_coverage_proof() -> None:
    session = MagicMock()
    evidence_id = uuid4()
    session.execute.return_value.scalar_one_or_none.return_value = evidence_id
    selected = replace(
        candidate(),
        sales_coverage_status="complete",
        sales_coverage_reason="verified_contiguous_sync_windows",
        sales_coverage_start_date=date(2026, 7, 3),
        sales_coverage_end_date=date(2026, 10, 17),
        sales_source_watermark="saleStatPageList:2026-07-03:2026-10-17",
        fee_scope_status="verified_wfs",
    )

    result = record_wfs_detection_evidence(
        session,
        collection_id=uuid4(),
        item_id="20500114893",
        candidate=selected,
        case_id=None,
        business_as_of_date=date(2026, 10, 17),
        detected_at=datetime(2026, 10, 26, tzinfo=UTC),
        persist=True,
    )

    assert result == evidence_id
    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT" in sql
    assert "DO NOTHING" in sql
    assert "DO UPDATE" not in sql
    assert "sales_source_watermark" in sql
    session.commit.assert_not_called()


@pytest.mark.parametrize(("persist", "is_backtest"), [(False, False), (True, True)])
def test_preview_and_backtest_never_persist_detection_evidence(
    persist: bool,
    is_backtest: bool,
) -> None:
    session = MagicMock()

    result = record_wfs_detection_evidence(
        session,
        collection_id=uuid4(),
        item_id="20500114893",
        candidate=candidate(),
        case_id=None,
        business_as_of_date=date(2026, 10, 17),
        detected_at=datetime(2026, 10, 26, tzinfo=UTC),
        persist=persist,
        is_backtest=is_backtest,
    )

    assert result is None
    session.execute.assert_not_called()


def test_case_display_is_scoped_and_cached():
    session = MagicMock()
    session.scalar.return_value = None
    row = ("item", "MOCK115-1A", "MOCK115", "店铺甲", "负责人甲")
    inserted = MagicMock()
    inserted.scalar_one_or_none.return_value = uuid4()
    session.execute.side_effect = [[row], inserted, inserted, [], inserted]
    cache = {}
    for store, item, expected in [
        (candidate().store_id, "item", row[2:]),
        (candidate().store_id, "other", (None, None, None)),
        ("other-store", "item", (None, None, None)),
    ]:
        create_wfs_case(
            session,
            item_id=item,
            candidate=replace(candidate(), store_id=store),
            execute=True,
            detect_enabled=True,
            case_create_enabled=True,
            display_cache=cache,
        )
        stmt = session.execute.call_args.args[0]
        params = stmt.compile(dialect=postgresql.dialect()).params
        assert (
            params["local_sku_snapshot"],
            params["store_name_snapshot"],
            params["owner_name_snapshot"],
        ) == expected
        assert "owner_ref" not in params
    assert session.execute.call_count == 5
