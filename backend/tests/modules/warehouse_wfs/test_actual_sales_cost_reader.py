from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.warehouse_wfs.actual_sales_cost_reader import (
    CANDIDATE_SQL,
    ActualWfsCoverage,
    collection_counts_valid,
    compose_wfs_cost,
    resolve_actual_sales_costs,
)


def _row(**changes):
    row = {
        "store_id": "store-a",
        "item_id": "item-a",
        "msku": "sku-a",
        "platform_order_no": "order-a",
        "collection_id": "collection-a",
        "settlement_date": date(2026, 11, 15),
        "actual_fee": Decimal("6.95"),
        "sales_num": Decimal("1"),
        "order_quantity": Decimal("1"),
        "currency_code": "USD",
        "eligible": True,
        "is_latest": True,
        "order_item_id": "item-a",
    }
    row.update(changes)
    return row


KEY = ("store-a", "item-a", "sku-a")


def test_identical_snapshots_are_not_charged_twice():
    result = resolve_actual_sales_costs(
        [
            _row(),
            _row(collection_id="collection-b", is_latest=False, eligible=False),
            _row(collection_id="collection-c", is_latest=False, eligible=False),
        ]
    )
    assert result[KEY] == ActualWfsCoverage(Decimal("6.95"), Decimal("1"), 1)


def test_different_orders_are_added():
    result = resolve_actual_sales_costs(
        [
            _row(),
            _row(platform_order_no="order-b"),
        ]
    )
    assert result[KEY] == ActualWfsCoverage(Decimal("13.90"), Decimal("2"), 2)


def test_zero_fee_is_valid():
    result = resolve_actual_sales_costs(
        [
            _row(actual_fee=Decimal("0")),
        ]
    )
    assert result[KEY].amount_usd == Decimal("0")


@pytest.mark.parametrize(
    "changes",
    [
        {"eligible": False},
        {"actual_fee": None},
        {"actual_fee": Decimal("-1")},
        {"sales_num": None},
        {"sales_num": Decimal("0")},
        {"order_quantity": Decimal("2")},
        {"currency_code": "CNY"},
    ],
)
def test_invalid_evidence_is_not_used(changes):
    assert resolve_actual_sales_costs([_row(**changes)]) == {}


@pytest.mark.parametrize(
    "changes",
    [
        {"actual_fee": Decimal("8.95")},
        {"item_id": "another-item"},
        {"settlement_date": date(2026, 11, 16)},
    ],
)
def test_conflicting_snapshots_are_isolated(changes):
    assert (
        resolve_actual_sales_costs(
            [
                _row(),
                _row(collection_id="collection-b", is_latest=False, eligible=False, **changes),
            ]
        )
        == {}
    )


def test_duplicate_inside_collection_is_rejected():
    assert resolve_actual_sales_costs([_row(), _row()]) == {}


def test_store_identity_is_never_shared():
    result = resolve_actual_sales_costs(
        [
            _row(),
            _row(store_id="store-b"),
        ]
    )
    assert len(result) == 2
    assert result[KEY].amount_usd == Decimal("6.95")


def _compose(
    actual,
    *,
    expected=Decimal("6"),
    surcharge=Decimal("0"),
    paid=Decimal("10"),
    disputed=False,
):
    return compose_wfs_cost(
        cost_quantity=Decimal("10"),
        paid_quantity=paid,
        expected_unit_usd=expected,
        reference_surcharge=surcharge,
        actual=actual,
        sample_disputed=disputed,
    )


def test_estimated_fee_without_actual_evidence():
    result = _compose(None)

    assert result.total_usd == Decimal("60")
    assert result.actual_usd is None
    assert result.source == "product_management"


def test_partial_actual_plus_uncovered_estimate():
    result = _compose(ActualWfsCoverage(Decimal("49"), Decimal("7"), 7))

    assert result.total_usd == Decimal("67")
    assert result.actual_usd == Decimal("49")
    assert result.covered_quantity == Decimal("7")
    assert result.variance_usd == Decimal("7")
    assert result.source == "actual_plus_estimate"


def test_partial_actual_does_not_double_charge_surcharge():
    result = _compose(
        ActualWfsCoverage(Decimal("49"), Decimal("7"), 7),
        surcharge=Decimal("10"),
    )

    assert result.total_usd == Decimal("70")
    assert result.estimated_surcharge_usd == Decimal("3")
    assert result.variance_usd == Decimal("0")


def test_full_actual_without_double_surcharge():
    result = _compose(
        ActualWfsCoverage(Decimal("70"), Decimal("10"), 10),
        surcharge=Decimal("10"),
    )

    assert result.total_usd == Decimal("70")
    assert result.estimated_surcharge_usd == Decimal("0")
    assert result.source == "walmart_statement"


def test_full_actual_without_expected_fee():
    result = _compose(
        ActualWfsCoverage(Decimal("65"), Decimal("10"), 10),
        expected=None,
    )

    assert result.total_usd == Decimal("65")
    assert "wfs_actual_without_expected_fee" in result.warnings


def test_partial_actual_without_remaining_estimate():
    result = _compose(
        ActualWfsCoverage(Decimal("49"), Decimal("7"), 7),
        expected=None,
    )

    assert result.actual_usd == Decimal("49")
    assert result.total_usd is None
    assert "wfs_uncovered_estimate_missing" in result.warnings


def test_zero_actual_fee_is_authoritative():
    result = _compose(ActualWfsCoverage(Decimal("0"), Decimal("10"), 10))

    assert result.total_usd == Decimal("0")


def test_excess_actual_quantity_is_isolated():
    result = _compose(ActualWfsCoverage(Decimal("77"), Decimal("11"), 11))

    assert result.total_usd == Decimal("60")
    assert result.actual_usd is None
    assert "wfs_actual_coverage_invalid" in result.warnings


def test_sample_dispute_blocks_actual_adoption():
    result = _compose(
        ActualWfsCoverage(Decimal("70"), Decimal("10"), 10),
        disputed=True,
    )

    assert result.actual_usd is None
    assert "wfs_actual_coverage_invalid" in result.warnings


def test_mixed_sample_partial_surcharge_is_not_guessed():
    result = _compose(
        ActualWfsCoverage(Decimal("49"), Decimal("7"), 7),
        surcharge=Decimal("8"),
        paid=Decimal("8"),
    )

    assert result.total_usd == Decimal("68")
    assert result.actual_usd is None
    assert "wfs_actual_sample_surcharge_unresolved" in result.warnings


@pytest.mark.parametrize(
    "changes",
    [
        {"is_latest": False},
        {"eligible": False},
        {"order_item_id": "different-item"},
        {"collection_id": None},
        {"settlement_date": None},
    ],
)
def test_missing_current_eligible_evidence_is_not_replaced_by_old(changes):
    assert resolve_actual_sales_costs([_row(**changes)]) == {}


def test_no_fallback_to_older_verified_snapshot():
    assert (
        resolve_actual_sales_costs(
            [
                _row(is_latest=False),
                _row(collection_id="collection-b", eligible=False),
            ]
        )
        == {}
    )


def test_two_current_copies_are_not_silently_selected():
    assert (
        resolve_actual_sales_costs(
            [
                _row(),
                _row(collection_id="collection-b"),
            ]
        )
        == {}
    )


def test_sql_preserves_old_conflicts_and_validates_order_scope():
    sql = " ".join(CANDIDATE_SQL.lower().split())
    assert "count(distinct o.source_order_id) = 1" in sql
    assert "count(nullif(trim(o.source_order_id), '')) = count(*)" in sql
    assert "count(distinct o.business_date_la) = 1" in sql
    assert "o.item_id as order_item_id" in sql
    assert "latest on true" in sql
    assert "left join lateral" in sql
    assert "and o.item_id = f.item_id" not in sql
    assert "coalesce(latest.id = f.collection_id, false) as is_latest" in sql
    assert "where f.source_account_ref = :account" in sql


def _collection(**changes):
    values = dict(
        finished_at=datetime(2026, 12, 14, tzinfo=UTC),
        collection_status="verified",
        wfs_scope_status="verified_wfs",
        expected_total=12,
        captured_count=12,
        verified_count=5,
        accepted_count=5,
        business_excluded_count=7,
        invalid_count=0,
        missing_store_count=0,
        duplicate_count=0,
        missing_identity_count=0,
    )
    values.update(changes)
    return SimpleNamespace(**values)


def test_collection_counts_require_manifest_and_persisted_evidence():
    assert collection_counts_valid(_collection(), 5, 5)
    assert not collection_counts_valid(_collection(), 4, 4)
    assert not collection_counts_valid(_collection(), 5, 4)
    assert not collection_counts_valid(_collection(expected_total=None), 5, 5)
    assert not collection_counts_valid(_collection(duplicate_count=1), 5, 5)
    assert not collection_counts_valid(_collection(business_excluded_count=6), 5, 5)
    assert not collection_counts_valid(_collection(wfs_scope_status="unverified"), 5, 5)
    assert not collection_counts_valid(_collection(finished_at=None), 5, 5)
    assert not collection_counts_valid(
        _collection(invalid_count=1, business_excluded_count=6), 5, 5
    )
