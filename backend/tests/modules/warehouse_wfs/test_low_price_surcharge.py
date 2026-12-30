"""Price boundaries, actual order comparison, incomplete sales and lineage guards."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.modules.product_management.calculations import (
    is_wfs_standard_item,
    wfs_low_price_surcharge_usd,
)
from app.modules.warehouse_wfs.anomaly_detection import (
    WfsSalesEvidence,
    WfsStandardFee,
    detect_wfs_anomalies,
)
from app.modules.warehouse_wfs.auto_case_writer import build_wfs_case_insert
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow, resolve_wfs_fees
from app.modules.warehouse_wfs.retail_price_reader import (
    read_v2_retail_unit_prices,
    retail_unit_price_from_sale,
)

D = Decimal
DAY = date(2026, 12, 7)
KEY = ("account-a", "123", "SKU-A")


def sale_row(amount: str = "19.98") -> dict:
    return {
        "platformCode": "10008",
        "storeId": "123",
        "currency": "USD",
        "transactionType": "销售",
        "fulfilmentType": "平台发货",
        "platformOrderNo": "order-a",
        "msku": "SKU-A",
        "uniqueId": "sale-a",
        "profitItems": {"commonSalesVolume": 2, "commonProductAmount": amount},
    }


def read_price(row: object, **kwargs: object) -> Decimal | None:
    return retail_unit_price_from_sale(
        row,
        store_id="123",
        msku="SKU-A",
        order_no="order-a",
        units=D("2"),
        **kwargs,
    )


@pytest.mark.parametrize(
    ("price", "standard_item", "expected"),
    [
        ("9.99", True, "1"),
        ("10", True, "0"),
        ("10.01", True, "0"),
        ("9.99", False, "0"),
    ],
)
def test_surcharge_boundary(price: str, standard_item: bool, expected: str) -> None:
    assert wfs_low_price_surcharge_usd(D(price), standard_item=standard_item) == D(expected)


@pytest.mark.parametrize("value", [None, D("0"), D("-1"), D("NaN"), D("Infinity")])
def test_missing_or_invalid_price_never_becomes_high_price(value: Decimal | None) -> None:
    assert wfs_low_price_surcharge_usd(value, standard_item=True) is None


def test_big_and_bulky_dimensions() -> None:
    assert is_wfs_standard_item(gross_weight_g=D("1000"), dimensions_cm=(D("20"), D("20"), D("20")))
    assert not is_wfs_standard_item(
        gross_weight_g=D("70000"), dimensions_cm=(D("20"), D("20"), D("20"))
    )
    assert not is_wfs_standard_item(
        gross_weight_g=D("1000"), dimensions_cm=(D("300"), D("20"), D("20"))
    )
    assert (
        is_wfs_standard_item(gross_weight_g=None, dimensions_cm=(D("20"), D("20"), D("20"))) is None
    )


def test_sale_quantity_and_price_boundary() -> None:
    assert read_price(sale_row()) == D("9.99")
    assert read_price(sale_row("20")) == D("10")
    assert read_price(sale_row("19.999")) == D("9.9995")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("storeId", "another-store"),
        ("currency", "CNY"),
        ("msku", "SKU-B"),
        ("platformOrderNo", "another-order"),
        ("platformCode", "10011"),
        ("transactionType", "其他"),
        ("fulfilmentType", "自发货"),
    ],
)
def test_sale_identity_mismatch(field: str, value: str) -> None:
    row = sale_row()
    row[field] = value
    assert read_price(row) is None


def test_price_conflict_and_dynamic_field() -> None:
    row = sale_row()
    row["profitItems"]["salesAmount"] = "24.00"
    assert read_price(row) is None
    row["profitItems"] = {"commonSalesVolume": 2, "walmartProductPrice": "19.98"}
    assert read_price(row) is None
    config = [
        {
            "itemField": "salesAmount",
            "fields": [
                {
                    "fieldName": "walmartProductPrice",
                    "displayName": "商品金额",
                    "platformCodes": ["10008"],
                }
            ],
        }
    ]
    assert read_price(row, config_list=config) == D("9.99")


def test_lineage_reader_duplicate_price_is_unresolved() -> None:
    session = MagicMock()
    fact_id = uuid4()
    record = {
        "id": fact_id,
        "sale_row": sale_row(),
        "config_list": None,
        "msku": "SKU-A",
        "platform_order_no": "order-a",
        "sales_num": D("2"),
    }
    session.execute.return_value.mappings.return_value = [record]
    args = {
        "collection_id": uuid4(),
        "run_id": uuid4(),
        "source_account_ref": "account-a",
        "store_id": "123",
    }
    assert read_v2_retail_unit_prices(session, **args) == {fact_id: D("9.99")}
    session.execute.return_value.mappings.return_value = [record, record]
    assert read_v2_retail_unit_prices(session, **args) == {}


def resolved(*orders: tuple[str, str, str | None, str]):
    rows = [
        SettlementFeeRow(
            source_account_ref=KEY[0],
            store_id=KEY[1],
            msku=KEY[2],
            platform_order_no=order,
            sales_num=D(qty),
            platform_logistics_amount=D("0"),
            wfs_shipment_fee_amount=D(fee) * D(qty),
            settlement_date=DAY.isoformat(),
            source_line_ref=order,
            fee_scope_status="verified_wfs",
            retail_unit_price_usd=D(price) if price is not None else None,
        )
        for order, qty, price, fee in orders
    ]
    return resolve_wfs_fees(rows)[0]


def standard() -> WfsStandardFee:
    return WfsStandardFee(
        source_account_ref=KEY[0],
        store_id=KEY[1],
        msku=KEY[2],
        unit_fee=D("3.45"),
        source="product_management_default_unconfirmed",
        rule_version="test-v1",
        low_price_surcharge_applicable=True,
    )


def test_normal_low_price_fee_does_not_create_case() -> None:
    result = detect_wfs_anomalies(
        [resolved(("low", "10", "9.99", "4.45"))], [standard()], as_of=DAY
    )
    assert not result.candidates
    assert result.normal_evidence[0].evidence_status == "NO_OVERCHARGE"
    assert result.normal_evidence[0].unit_overcharge == D("0")
    assert not result.normal_evidence[0].case_eligible


def test_exact_ten_overcharge_and_missing_sales_are_independent() -> None:
    result = detect_wfs_anomalies([resolved(("high", "10", "10", "4.45"))], [standard()], as_of=DAY)
    candidate = result.candidates[0]
    assert candidate.case_eligible
    assert candidate.standard_unit_fee == D("3.45")
    assert candidate.unit_overcharge == D("1")
    assert candidate.theoretical_overcharge == D("10.00")
    assert candidate.legacy_estimated_overcharge is None
    assert candidate.sales_coverage_status == "missing"
    statement = build_wfs_case_insert(item_id="item-a", candidate=candidate)
    values = {column.key: value.value for column, value in statement._values.items()}
    assert values["estimated_recover_amount"] == D("10")
    assert values["estimate_formula"] == "verified_order_sample_overcharge"
    assert values["claim_amount"] is None


def test_mixed_prices_use_order_specific_expected_fee() -> None:
    actual = resolved(
        ("normal-low", "10", "9.99", "4.45"),
        ("abnormal-high", "10", "10", "4.45"),
        ("abnormal-low", "10", "9", "5.90"),
    )
    result = detect_wfs_anomalies(
        [actual],
        [standard()],
        {KEY: WfsSalesEvidence(D("100"), DAY, DAY, "complete")},
        as_of=DAY,
    )
    candidate = result.candidates[0]
    assert candidate.case_eligible
    assert candidate.theoretical_overcharge == D("24.50")
    assert candidate.legacy_estimated_overcharge is None


def test_missing_price_is_not_normal_or_overcharge() -> None:
    result = detect_wfs_anomalies(
        [resolved(("missing", "10", None, "4.45"))], [standard()], as_of=DAY
    )
    assert not result.candidates
    assert not result.normal_evidence
    assert result.unresolved_price == 1


def test_incomplete_sales_does_not_extrapolate_sample() -> None:
    result = detect_wfs_anomalies(
        [resolved(("low", "10", "9.99", "5.90"))],
        [standard()],
        {KEY: WfsSalesEvidence(D("1000"), DAY, DAY, "partial")},
        as_of=DAY,
    )
    candidate = result.candidates[0]
    assert candidate.case_eligible
    assert candidate.theoretical_overcharge == D("14.50")
    assert candidate.legacy_estimated_overcharge is None


def test_big_and_bulky_uses_base_without_price_addon() -> None:
    result = detect_wfs_anomalies(
        [resolved(("large", "10", "9.99", "4.45"))],
        [replace(standard(), low_price_surcharge_applicable=False)],
        as_of=DAY,
    )
    assert result.candidates[0].unit_overcharge == D("1")
    assert result.candidates[0].case_eligible


@pytest.mark.parametrize(
    "qty,fee,base,minimum",
    [
        ("24", "290.70", "5.75", "6814.80"),
        ("15", "139.50", "4.95", "2003.25"),
        ("1", "290.70", "5.75", "283.95"),
    ],
)
def test_missing_price_proven_excess_is_review_only(qty, fee, base, minimum):
    result = detect_wfs_anomalies(
        [resolved(("missing", qty, None, fee))], [replace(standard(), unit_fee=D(base))], as_of=DAY
    )
    (candidate,) = result.candidates
    assert candidate.evidence_status == "REVIEW_REQUIRED" and not candidate.case_eligible
    assert candidate.theoretical_overcharge == D(minimum)
    assert candidate.legacy_estimated_overcharge is None
    assert result.unresolved_price == 1 and not result.normal_evidence


@pytest.mark.parametrize(
    "age,status", [(15, "STALE"), (-1, "FUTURE_EVIDENCE"), (14, "REVIEW_REQUIRED")]
)
def test_floor_never_approves_or_recovers(age, status):
    from datetime import timedelta

    a = resolved(("missing", "10", None, "5.90"), ("normal", "10", "11", "3.45"))
    result = detect_wfs_anomalies([a], [standard()], as_of=DAY + timedelta(days=age))
    (c,) = result.candidates
    assert c.evidence_status == status and not c.case_eligible
    assert not result.normal_evidence and c.theoretical_overcharge == D("14.50")
    assert not detect_wfs_anomalies(
        [replace(a, fee_scope_status="unverified")], [standard()], as_of=DAY
    ).candidates


def test_review_uses_actual_multi_unit_debit():
    result = detect_wfs_anomalies(
        [resolved(("multi", "10", None, "5.009"))], [standard()], as_of=DAY
    )
    assert result.candidates[0].theoretical_overcharge == D("5.59")
