"""Synthetic fixtures for the observed Lingxing V2 order/fee split."""

from datetime import date
from decimal import Decimal

import pytest

from app.modules.warehouse_wfs.settlement_v2 import (
    WfsV2CollectionError,
    normalize_v2_collection,
)


def row(uid, *, txn="销售", qty=0, fee=0, order="order-1", **overrides):
    return {
        "storeId": "123",
        "platformCode": "10008",
        "currency": "USD",
        "uniqueId": uid,
        "msku": "SKU-1",
        "platformOrderNo": order,
        "settlementTime": "2026-11-27",
        "transactionType": txn,
        "fulfilmentType": "平台发货",
        "profitItems": {
            "commonSalesVolume": qty,
            "walmartWfsDeliveryFee": fee,
        },
        **overrides,
    }


def normalize(rows, *, expected_total=None):
    return normalize_v2_collection(
        rows,
        expected_total=len(rows) if expected_total is None else expected_total,
        expected_store_id="123",
        window_start=date(2026, 11, 1),
        window_end=date(2026, 11, 30),
    )


def test_fee_and_quantity_are_paired_across_rows():
    result = normalize(
        [
            row("fee", txn="其他", fee="-10.35"),
            row("sale", qty=2),
        ]
    )
    assert result.eligible_for_detection
    order = result.orders[0]
    assert order.actual_fee == Decimal("10.35")
    assert order.sales_units == Decimal("2")
    assert order.sale_source_id == "sale"
    assert order.fee_source_ids == ("fee",)


def test_separate_skus_and_orders_never_borrow_quantity():
    result = normalize(
        [
            row("fee", txn="其他", fee="-6.95"),
            row("other-order", qty=1, order="order-2"),
            row("other-sku", qty=1, msku="SKU-2"),
        ]
    )
    assert result.missing_sales_count == 1
    assert not result.orders
    assert not result.eligible_for_detection


def test_multiple_sales_not_guessed():
    result = normalize(
        [
            row("fee", txn="其他", fee="-6.95"),
            row("sale1", qty=1),
            row("sale2", qty=1),
        ]
    )
    assert result.multiple_sales_count == 1
    assert not result.eligible_for_detection


def test_multiple_charge_lines_aggregate_but_quantity_counted_once():
    result = normalize(
        [
            row("sale", qty=2),
            row("fee1", txn="其他", fee="-6.95"),
            row("fee2", txn="其他", fee="-6.95"),
        ]
    )
    assert result.orders[0].actual_fee == Decimal("13.90")
    assert result.orders[0].sales_units == Decimal("2")


def test_credit_never_becomes_charge():
    result = normalize(
        [
            row("sale", qty=1),
            row("fee", txn="其他", fee="-6.95"),
            row("credit", txn="其他", fee="6.95"),
        ]
    )
    assert result.credit_review_count == 1
    assert not result.eligible_for_detection


def test_sale_without_charge_not_zero_fee_evidence():
    result = normalize([row("sale", qty=1)])
    assert result.sale_without_fee_count == 1
    assert not result.eligible_for_detection


@pytest.mark.parametrize(
    "overrides",
    [
        {"storeId": "456"},
        {"currency": "CNY"},
        {"platformCode": "999"},
        {"settlementTime": "2026-12-01"},
        {"uniqueId": ""},
        {"profitItems": {"commonSalesVolume": 1}},
    ],
)
def test_rejects_unverified_provider_rows(overrides):
    with pytest.raises(WfsV2CollectionError):
        normalize([row("sale", qty=1, **overrides)])


def test_rejects_incomplete_or_duplicate_collection():
    with pytest.raises(WfsV2CollectionError, match="INCOMPLETE"):
        normalize([row("sale", qty=1)], expected_total=2)
    with pytest.raises(WfsV2CollectionError, match="DUPLICATE"):
        normalize([row("sale", qty=1), row("sale", qty=1)])


def test_ignores_unrelated_other_fee_without_order():
    result = normalize(
        [
            row("sale", qty=1),
            row("fee", txn="其他", fee="-6.95"),
            row("storage", txn="其他", fee=0, order="", fulfilmentType=None),
        ]
    )
    assert result.eligible_for_detection
    assert result.orders[0].actual_fee == Decimal("6.95")


def test_mixed_orders_keep_valid_facts_and_review_identity():
    result = normalize(
        [
            row("good-sale", qty=2, order="good"),
            row("good-fee", txn="其他", fee="-13.90", order="good"),
            row("missing-fee", txn="其他", fee="-6.95", order="missing", msku="SKU-2"),
            row("credit-sale", qty=1, order="credit", msku="SKU-3"),
            row("credit-fee", txn="其他", fee="6.95", order="credit", msku="SKU-3"),
            row("multi-sale-a", qty=1, order="multi", msku="SKU-4"),
            row("multi-sale-b", qty=1, order="multi", msku="SKU-4"),
            row("multi-fee", txn="其他", fee="-6.95", order="multi", msku="SKU-4"),
        ]
    )
    assert len(result.orders) == 1
    assert result.orders[0].platform_order_no == "good"
    assert result.orders[0].actual_fee == Decimal("13.90")
    assert {
        (review.platform_order_no, review.msku, review.reason) for review in result.order_reviews
    } == {
        ("missing", "SKU-2", "missing_sales"),
        ("credit", "SKU-3", "fee_credit"),
        ("multi", "SKU-4", "multiple_sales"),
    }
    assert not result.eligible_for_detection


@pytest.mark.parametrize("valid_count", [231, 518, 1554])
def test_cross_window_fee_isolates_only_one_order(valid_count: int) -> None:
    current = [
        entry
        for index in range(valid_count)
        for entry in (
            row(f"sale-{index}", order=f"order-{index}", qty=1),
            row(f"fee-{index}", order=f"order-{index}", txn="其他", fee="-6.95"),
        )
    ]
    current.append(row("boundary-fee", order="boundary", msku="SKU-B", txn="其他", fee="-6.95"))
    prior = [
        row(
            "boundary-sale",
            order="boundary",
            msku="SKU-B",
            qty=2,
            settlementTime="2026-10-31",
        ),
        row(
            "prior-fee",
            order="boundary",
            msku="SKU-B",
            txn="其他",
            fee="-6.95",
            settlementTime="2026-10-31",
        ),
    ]
    result = normalize_v2_collection(
        current,
        expected_total=len(current),
        expected_store_id="123",
        window_start=date(2026, 11, 1),
        window_end=date(2026, 11, 30),
        prior_rows=prior,
        prior_window_start=date(2026, 9, 2),
    )
    assert len(result.orders) == valid_count
    assert result.fee_order_count == valid_count + 1
    assert result.boundary_review_count == 1
    assert result.missing_sales_count == 0
    assert result.multiple_sales_count == 0
    assert result.credit_review_count == 0
    assert sum(order.actual_fee for order in result.orders) == Decimal("6.95") * valid_count
    assert len(result.order_reviews) == 1
    review = result.order_reviews[0]
    assert (review.platform_order_no, review.msku, review.reason) == (
        "boundary",
        "SKU-B",
        "boundary_fee",
    )
    assert review.fee_source_ids == ("boundary-fee",)


def test_unverified_fulfilment_isolates_order_and_preserves_other_facts():
    result = normalize(
        [
            row("bad-sale", qty=1, fulfilmentType=""),
            row("bad-fee", txn="其他", fee="-10.55", fulfilmentType=""),
            row("same-order-fee", txn="其他", fee="-2"),
            row("good-sale", qty=1, order="good", msku="SKU-2"),
            row("good-fee", txn="其他", fee="-6.95", order="good", msku="SKU-2"),
        ]
    )
    assert len(result.orders) == 1
    assert result.orders[0].msku == "SKU-2"
    assert result.orders[0].actual_fee == Decimal("6.95")
    assert len(result.order_reviews) == 1
    review = result.order_reviews[0]
    assert review.reason == "fulfilment_unverified"
    assert set(review.fee_source_ids) == {"bad-fee", "same-order-fee"}
    assert not result.eligible_for_detection


def test_unverified_fulfilment_requires_order_identity():
    with pytest.raises(WfsV2CollectionError, match="ORDER_IDENTITY_REQUIRED"):
        normalize([row("fee", txn="其他", fee="-10.55", order="", fulfilmentType="")])
