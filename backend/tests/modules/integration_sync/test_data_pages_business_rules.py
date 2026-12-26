from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest
from sqlalchemy.orm import Session

from app.modules.integration_sync.data_pages_business_rules import (
    CANCELLED_VERIFIED_SAMPLE_RULE_VERSION,
    CHINA_TZ,
    HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
    DataPagesRealSyncRunner,
    _is_valid_sample,
    _refund_amounts,
    _sample_window_china,
)
from app.modules.integration_sync.data_pages_mart_invariants import DataPagesMartInvariantError
from app.modules.integration_sync.data_pages_real_sync import _order_purchase_date_la


class _ScalarResult:
    def all(self) -> list[dict[str, object]]:
        return []

    def __iter__(self):
        return iter(self.all())

    def scalar_one(self) -> int:
        return 0

    def mappings(self) -> "_ScalarResult":
        return self

    def first(self) -> None:
        return None

    def one(self) -> dict[str, object]:
        return {
            "listing_count": 0,
            "listing_id": None,
            "sales_count": 0,
            "sales_id": None,
        }


class _MappingResult:
    def __init__(self) -> None:
        self._row = None

    def mappings(self) -> "_MappingResult":
        return self

    def first(self) -> None:
        return self._row


class _CaptureSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def execute(self, statement: object, params: dict[str, Any] | None = None) -> _ScalarResult:
        self.calls.append((str(statement), params))
        return _ScalarResult()


class _MatchCaptureSession(_CaptureSession):
    def execute(self, statement: object, params: dict[str, Any] | None = None) -> _MappingResult:
        self.calls.append((str(statement), params))
        return _MappingResult()


def _runner(session: object | None = None) -> DataPagesRealSyncRunner:
    runner = DataPagesRealSyncRunner(
        session=cast(Session, session or object()),
        client=None,
        source_account_ref="primary",
        business_date=date(2026, 9, 1),
        page_size=100,
        campaign_type="SP",
        max_advertisers=10,
    )
    runner.store_ids = ("store-a",)
    return runner


def _sample_upsert_params(session: _CaptureSession) -> dict[str, Any]:
    params = next(
        params
        for sql, params in session.calls
        if "insert into fact_walmart_sample_order_items" in sql and "on conflict" in sql
    )
    assert params is not None
    return params


def test_sample_order_window_converts_fixed_utc_minus_7_to_china_time() -> None:
    start_at, end_at = _sample_window_china(date(2026, 9, 1))

    assert start_at.strftime("%Y-%m-%d %H:%M:%S") == "2026-09-01 15:00:00"
    assert end_at.strftime("%Y-%m-%d %H:%M:%S") == "2026-09-02 14:59:59"
    assert start_at.utcoffset() == timedelta(hours=8)
    assert end_at.utcoffset() == timedelta(hours=8)


def test_sample_order_and_generic_order_share_la_business_day_window() -> None:
    runner = _runner()

    sample_body = runner._sample_order_body(offset=0, size=100)
    generic_body = runner._order_body(offset=0, size=100)

    assert (
        datetime.fromtimestamp(sample_body["start_time"], CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
        == "2026-09-01 15:00:00"
    )
    assert (
        datetime.fromtimestamp(sample_body["end_time"], CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
        == "2026-09-02 14:59:59"
    )
    assert (
        datetime.fromtimestamp(generic_body["start_time"], CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
        == "2026-09-01 15:00:00"
    )
    assert (
        datetime.fromtimestamp(generic_body["end_time"], CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
        == "2026-09-02 14:59:59"
    )


@pytest.mark.parametrize(
    ("business_day", "inclusive_seconds"),
    [
        (date(2026, 10, 1), 86_399),
        (date(2026, 10, 17), 86_399),
        (date(2026, 11, 1), 89_999),
    ],
)
def test_order_windows_cover_la_business_dates_and_dst(
    business_day: date,
    inclusive_seconds: int,
) -> None:
    runner = _runner()
    runner.business_date = business_day

    sample_body = runner._sample_order_body(offset=0, size=3)
    generic_body = runner._order_body(offset=0, size=3)

    assert sample_body["start_time"] == generic_body["start_time"]
    assert sample_body["end_time"] == generic_body["end_time"]
    assert sample_body["end_time"] - sample_body["start_time"] == inclusive_seconds
    assert _order_purchase_date_la(sample_body["start_time"]) == business_day
    assert _order_purchase_date_la(sample_body["end_time"]) == business_day


def test_sample_rule_uses_provider_status_and_normalized_cancel_time() -> None:
    assert _is_valid_sample(Decimal("0"), 0, 9) is True
    assert _is_valid_sample(Decimal("0"), "0", "9") is True
    assert _is_valid_sample(Decimal("0"), None, 9) is True
    assert _is_valid_sample(Decimal("0"), 0.0, "9") is True
    assert _is_valid_sample(Decimal("0"), "0.0", "9") is True
    assert _is_valid_sample(Decimal("0"), 0, 7) is False
    assert _is_valid_sample(Decimal("0"), "2026-09-01 10:00:00", None) is False
    assert _is_valid_sample(Decimal("0"), "2026-09-01 10:00:00", 9) is False
    assert _is_valid_sample(Decimal("1"), None, 9) is False


def test_sample_writer_keeps_required_business_fields() -> None:
    session = _CaptureSession()
    runner = _runner(session)

    written = runner._write_sample_orders(
        [
            {
                "global_order_no": "global-1",
                "global_purchase_time": str(
                    int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())
                ),
                "store_id": "store-a",
                "store_name": "Store A",
                "amount_currency": "USD",
                "status": 9,
                "transaction_info": [{"order_total_amount": "0"}],
                "platform_info": [{"platform_code": "10008", "cancel_time": 0}],
                "item_info": [
                    {
                        "id": "line-1",
                        "platform_order_no": "platform-1",
                        "local_sku": "SKU-1",
                        "msku": "MSKU-1",
                        "quantity": "2",
                        "unit_price_amount": "9.99",
                    }
                ],
            }
        ]
    )

    assert written == 1
    params = _sample_upsert_params(session)
    assert params["platform_order_no"] == "platform-1"
    assert params["source_order_line_id"] == "line-1"
    assert params["store_name"] == "Store A"
    assert params["local_sku"] == "SKU-1"
    assert params["msku"] == "MSKU-1"
    assert params["quantity"] == Decimal("2")
    assert params["unit_price_amount"] == Decimal("9.99")
    assert params["order_total_amount"] == Decimal("0")
    assert params["platform_code"] == "10008"
    assert params["cancel_time_raw"] == "0"
    assert params["is_cancelled"] is False
    assert params["is_valid_sample"] is False
    assert params["sample_rule_version"] == "candidate-unverified-v5"


def test_sample_item_resolution_requires_unique_listing_and_checks_conflicting_salestat() -> None:
    session = _CaptureSession()
    runner = _runner(session)

    unresolved = runner._resolve_sample_items()

    assert unresolved == 0
    assert len(session.calls) == 4

    enrich_sql = session.calls[0][0]
    assert "with listing_candidates as" in enrich_sql
    assert "join dim_walmart_listings l" in enrich_sql
    assert "count(distinct l.item_id) as item_count" in enrich_sql
    assert "join fact_walmart_sales_item_daily f" in enrich_sql
    assert "count(distinct f.item_id) as item_count" in enrich_sql
    assert "left join sales_candidates f" in enrich_sql
    assert "l.item_count=1 and (f.id is null or " in enrich_sql
    assert "f.item_count=1 and l.item_id=f.item_id" in enrich_sql
    assert "set item_id=r.item_id" in enrich_sql

    approval_sql = session.calls[1][0]
    assert "set is_valid_sample=true" in approval_sql
    assert "s.order_total_amount=0" in approval_sql
    assert "dim_walmart_listings" in approval_sql
    assert "fact_walmart_sales_item_daily" not in approval_sql

    unresolved_sql = session.calls[2][0]
    assert "l.store_id=s.store_id and l.item_id=s.item_id" in unresolved_sql
    assert "f.store_id=s.store_id and f.item_id=s.item_id" in unresolved_sql
    assert "trim(f.msku)=trim(s.msku)" in unresolved_sql
    assert "f.allocation_status='direct'" in unresolved_sql


def test_sample_resolver_enriches_unverified_candidates_without_verifying() -> None:
    session = _CaptureSession()
    runner = _runner(session)
    assert runner._resolve_sample_items() == 0
    assert "and s.item_id is null" in session.calls[0][0]
    assert "and s.is_valid_sample=true and s.item_id is null" not in session.calls[0][0]
    assert (
        "sample_rule_version in "
        "(:historical_rule,:verified_rule,'owner-approved-raw-zero-full-discount-v1')"
    ) in session.calls[3][0]


def test_confirmed_sample_replay_is_protected_and_changes_block_mart() -> None:
    class ChangedSession(_CaptureSession):
        def execute(self, statement: object, params: dict[str, Any] | None = None) -> _ScalarResult:
            statement_text = str(statement)
            self.calls.append((statement_text, params))
            if (
                "select count(*)" in statement_text
                and "sample_rule_version=:changed_rule" in statement_text
            ):

                class OneResult:
                    def scalar_one(self) -> int:
                        return 1

                return OneResult()  # type: ignore[return-value]
            return _ScalarResult()

    row = {
        "global_order_no": "synthetic-order",
        "reference_no": "synthetic-ref",
        "global_purchase_time": str(int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())),
        "store_id": "store-a",
        "transaction_info": [{"order_total_amount": "0"}],
        "item_info": [
            {
                "order_item_no": "line-1",
                "quantity": "1",
                "unit_price_amount": "10.00",
            }
        ],
    }
    session = ChangedSession()
    runner = _runner(session)
    with pytest.raises(DataPagesMartInvariantError, match="DATA_PAGES_VERIFIED_SAMPLE_CHANGED"):
        runner._write_sample_orders([row])
    sql_calls = [sql for sql, _ in session.calls]
    assert any("and is_valid_sample=false" in sql for sql in sql_calls)
    assert any(
        "then :changed_rule else excluded.sample_rule_version end" in sql for sql in sql_calls
    )
    assert "then coalesce(excluded.item_id,fact_walmart_sample_order_items.item_id)" in next(
        sql for sql in sql_calls if "on conflict" in sql
    )


def test_historical_v3_sample_rule_is_preserved_by_identical_replay() -> None:
    session = _CaptureSession()
    runner = _runner(session)
    row = {
        "global_order_no": "synthetic-order",
        "global_purchase_time": str(int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())),
        "store_id": "store-a",
        "transaction_info": [{"order_total_amount": "0"}],
        "item_info": [
            {
                "order_item_no": "line-1",
                "platform_order_no": "platform-1",
                "quantity": "1",
                "unit_price_amount": "10.00",
            }
        ],
    }

    assert runner._write_sample_orders([row]) == 1

    upsert_sql, params = next(
        (sql, params) for sql, params in session.calls if "on conflict" in sql
    )
    assert params is not None
    assert params["historical_rule"] == HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION
    assert "sample_rule_version in (:historical_rule,:verified_rule)" in upsert_sql
    assert "then fact_walmart_sample_order_items.sample_rule_version" in upsert_sql
    assert any("and is_valid_sample=false" in sql for sql, _ in session.calls)


def test_unknown_verified_sample_rule_blocks_before_candidate_cleanup() -> None:
    class UnsupportedSession(_CaptureSession):
        def execute(self, statement: object, params: dict[str, Any] | None = None) -> _ScalarResult:
            statement_text = str(statement)
            self.calls.append((statement_text, params))
            if "sample_rule_version not in" in statement_text:

                class OneResult:
                    def scalar_one(self) -> int:
                        return 1

                return OneResult()  # type: ignore[return-value]
            return _ScalarResult()

    session = UnsupportedSession()
    runner = _runner(session)
    with pytest.raises(
        DataPagesMartInvariantError,
        match="DATA_PAGES_SAMPLE_RULE_VERSION_UNSUPPORTED",
    ):
        runner._write_sample_orders([])

    assert len(session.calls) == 1
    assert not any("delete from fact_walmart_sample_order_items" in sql for sql, _ in session.calls)


def test_sample_empty_items_counted_as_unresolved() -> None:
    session = _CaptureSession()
    runner = _runner(session)
    assert (
        runner._write_sample_orders(
            [
                {
                    "global_purchase_time": str(
                        int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())
                    ),
                    "transaction_info": [{"order_total_amount": "0"}],
                    "item_info": [],
                }
            ]
        )
        == 0
    )
    assert runner.summary.sample_unresolved_rows == 1


def test_refund_quantity_comes_from_return_api_quantity_display() -> None:
    session = _CaptureSession()
    runner = _runner(session)

    written = runner._write_refunds(
        [
            {
                "returnType": "REFUND",
                "returnOrderId": "return-1",
                "storeId": "store-a",
                "customerOrderId": "order-1",
                "items": [
                    {
                        "returnLineId": "return-line-1",
                        "purchaseOrderId": "purchase-1",
                        "itemId": "item-1",
                        "msku": "MSKU-1",
                        "localSku": "SKU-1",
                        "quantityDisplay": "3.5",
                        "lineTotalAmount": "59.50",
                        "lineTotalCurrency": "USD",
                        "currentRefundStatus": "REFUND_COMPLETED",
                    }
                ],
            }
        ]
    )

    assert written == 1
    params = session.calls[1][1]
    assert params is not None
    assert params["quantity"] == Decimal("3.5")

    gross, commission, net = _refund_amounts(
        Decimal("20"),
        params["quantity"],
        Decimal("0.15"),
    )
    assert gross == Decimal("70.0")
    assert commission == Decimal("10.500")
    assert net == Decimal("59.500")


def test_refund_order_match_types_nullable_text_parameters() -> None:
    session = _MatchCaptureSession()
    runner = _runner(session)

    matched = runner._match_refund_order_line(
        {
            "customer_order_id": "order-1",
            "purchase_order_id": None,
            "store_id": None,
            "item_id": None,
            "local_sku": "SKU-1",
            "msku": None,
        }
    )

    assert matched is None
    sql = session.calls[0][0]
    assert "cast(:customer_order_id as text) is not null" in sql
    assert "cast(:purchase_order_id as text) is not null" in sql
    assert "cast(:store_id as text) is null" in sql
    assert "cast(:item_id as text) is not null" in sql
    assert "trim(cast(:local_sku as text))" in sql
    assert "cast(:msku as text) is not null" in sql


def test_daily_sales_mart_is_based_on_salestat_and_joins_sku_cost_sources() -> None:
    session = _CaptureSession()
    runner = _runner(session)

    runner._refresh_daily_sales_mart()

    statements = [sql.lower() for sql, _ in session.calls]
    (insert_at,) = [
        i for i, sql in enumerate(statements) if "insert into mart_daily_sales_item_day" in sql
    ]
    (delete_at,) = [
        i for i, sql in enumerate(statements) if "delete from mart_daily_sales_item_day" in sql
    ]
    assert delete_at < insert_at
    assert any("pg_advisory_xact_lock" in sql for sql in statements[:delete_at])
    assert any("mart_daily_sales_item_day" in sql for sql in statements[:delete_at])
    insert_sql = session.calls[insert_at][0]
    assert "from fact_walmart_sales_item_daily" in insert_sql
    assert "fact_walmart_sample_order_items" in insert_sql
    assert "dws_walmart_refund_business_amounts" in insert_sql
    assert "dwd_lingxing_sku_product_info_current" in insert_sql
    assert "dws_product_management_pricing_current" in insert_sql
    assert "ref_store_commission_rule_versions" in insert_sql
    assert "'basis','fact_walmart_sales_item_daily'" in insert_sql


def test_refund_writer_keeps_event_day_current_on_conflict() -> None:
    session = _CaptureSession()
    runner = _runner(session)

    runner._write_refunds(
        [
            {
                "returnType": "REFUND",
                "returnOrderId": "return-1",
                "storeId": "store-a",
                "items": [
                    {
                        "purchaseOrderId": "purchase-1",
                        "msku": "MSKU-1",
                        "currentRefundStatus": "REFUND_COMPLETED",
                        "quantityDisplay": "1",
                        "lineTotalAmount": "20.00",
                    }
                ],
            }
        ]
    )

    insert_sql = session.calls[1][0]
    assert "business_date_la=excluded.business_date_la" in insert_sql


def test_refund_writer_ignores_non_completed_refunds() -> None:
    session = _CaptureSession()
    runner = _runner(session)

    written = runner._write_refunds(
        [
            {
                "returnType": "REFUND",
                "returnOrderId": "return-1",
                "storeId": "store-a",
                "items": [
                    {
                        "purchaseOrderId": "purchase-1",
                        "msku": "MSKU-1",
                        "currentRefundStatus": "NOT_REFUNDED",
                        "quantityDisplay": "1",
                        "lineTotalAmount": "20.00",
                    }
                ],
            }
        ]
    )

    assert written == 0
    assert len(session.calls) == 1


def test_sample_writer_preserves_full_item_discount_as_unverified_candidate() -> None:
    session = _CaptureSession()
    runner = _runner(session)
    written = runner._write_sample_orders(
        [
            {
                "global_order_no": "global-2",
                "reference_no": "reference-2",
                "global_purchase_time": str(
                    int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())
                ),
                "store_id": "store-a",
                "status": 9,
                "transaction_info": [{"order_total_amount": "10.00"}],
                "item_info": [
                    {
                        "order_item_no": "line-2",
                        "msku": "MSKU-1",
                        "item_id": "item-1",
                        "quantity": "2",
                        "item_price_amount": "24.99",
                        "unit_price_amount": "12.495",
                        "discount_amount": "24.99",
                    }
                ],
            }
        ]
    )
    assert written == 1
    params = _sample_upsert_params(session)
    assert params["platform_order_no"] == "reference-2"
    assert params["source_order_line_id"] == "line-2"
    assert params["unit_price_amount"] == Decimal("12.495")
    assert params["is_valid_sample"] is False


def test_sample_writer_quarantines_missing_order_line_identity() -> None:
    session = _CaptureSession()
    runner = _runner(session)
    row = {
        "global_order_no": "global-3",
        "reference_no": "reference-3",
        "global_purchase_time": str(int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())),
        "store_id": "store-a",
        "status": 9,
        "transaction_info": [{"order_total_amount": "0"}],
        "item_info": [{"msku": "MSKU-1", "quantity": 1, "item_price_amount": "24.99"}],
    }
    assert runner._write_sample_orders([row]) == 0
    assert runner.summary.sample_unresolved_rows == 1


def test_sample_order_window_handles_dst_switch() -> None:
    winter_start, winter_end = _sample_window_china(date(2026, 12, 1))
    assert winter_start.strftime("%Y-%m-%d %H:%M:%S") == "2026-12-01 16:00:00"
    assert winter_end.strftime("%Y-%m-%d %H:%M:%S") == "2026-12-02 15:59:59"
    runner = _runner()
    runner.business_date = date(2026, 12, 1)
    assert runner._order_body(0, 20)["start_time"] == runner._sample_order_body(0, 20)["start_time"]


def test_sample_writer_quarantines_ambiguous_multiple_unit_prices() -> None:
    row = {
        "global_order_no": "global-multi",
        "reference_no": "reference-multi",
        "global_purchase_time": str(int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())),
        "store_id": "store-a",
        "status": 9,
        "transaction_info": [{"order_total_amount": "0"}],
        "item_info": [
            {
                "order_item_no": "line-multi",
                "quantity": "2",
                "item_price_amount": "24.99",
                "discount_amount": "24.99",
            }
        ],
    }
    session = _CaptureSession()
    runner = _runner(session)
    assert runner._write_sample_orders([row]) == 1
    assert runner.summary.sample_unresolved_rows == 1
    params = _sample_upsert_params(session)
    assert params["unit_price_amount"] is None
    assert params["is_valid_sample"] is False


def test_raw_sample_is_not_auto_verified_by_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WALMART_SAMPLE_AUTO_VERIFY", "20261001-20261017")

    session = _CaptureSession()
    runner = _runner(session)
    runner.business_date = date(2026, 10, 16)
    runner._hotfix_unique_sample_item_id = lambda *_args: "item-a"  # type: ignore[method-assign]

    row = {
        "global_order_no": "synthetic-raw-order",
        "global_purchase_time": str(int(datetime(2026, 10, 17, 4, tzinfo=CHINA_TZ).timestamp())),
        "store_id": "store-a",
        "status": 9,
        "amount_currency": "USD",
        "transaction_info": [{"order_total_amount": "0"}],
        "platform_info": [{"platform_code": "10008", "cancel_time": 0}],
        "item_info": [
            {
                "order_item_no": "synthetic-raw-line",
                "platform_order_no": "synthetic-platform-order",
                "item_id": "item-a",
                "msku": "MSKU-1",
                "local_sku": "SKU-1",
                "quantity": "1",
                "unit_price_amount": "10",
                "item_price_amount": "10",
                "discount_amount": "10",
            }
        ],
    }

    assert runner._write_sample_orders([row]) == 1
    params = _sample_upsert_params(session)
    assert params["is_valid_sample"] is False
    assert params["sample_rule_version"] == "candidate-unverified-v5"
    assert params["item_id"] == "item-a"

    upsert_sql = next(
        sql for sql, _ in session.calls if "insert into fact_walmart_sample_order_items" in sql
    )
    assert (
        "where fact_walmart_sample_order_items.sample_rule_version "
        "<> 'owner-approved-raw-zero-full-discount-v1'"
    ) in upsert_sql


@pytest.mark.parametrize(
    ("prior_cancelled", "cancel_time", "observed_sku", "should_revoke"),
    [
        (False, "1795639001", "SKU-1", True),
        (True, "1795639001", "SKU-1", True),
        (False, "1795639001", "DIFFERENT-SKU", False),
        (False, "unknown", "SKU-1", False),
        (True, "0", "SKU-1", False),
    ],
)
def test_verified_sample_cancellation_transition(
    prior_cancelled: bool, cancel_time: str, observed_sku: str, should_revoke: bool
) -> None:
    prior = {
        "business_date_utc_minus_7": date(2026, 9, 1),
        "source_order_id": "synthetic-order",
        "platform_order_no": "synthetic-platform",
        "store_id": "store-a",
        "platform_code": "10008",
        "source_order_line_id": "line-1",
        "item_id": "item-a",
        "msku": "MSKU-1",
        "local_sku": "SKU-1",
        "quantity": Decimal("1"),
        "unit_price_amount": Decimal("10"),
        "unit_price_currency_code": "USD",
        "order_total_amount": Decimal("0"),
        "order_total_currency_code": "USD",
        "cancel_time_raw": "1795639001" if prior_cancelled else "0",
        "is_cancelled": prior_cancelled,
        "sample_rule_version": (
            CANCELLED_VERIFIED_SAMPLE_RULE_VERSION
            if prior_cancelled
            else "provider-verified-sample-v5"
        ),
    }

    class PriorResult:
        def mappings(self) -> "PriorResult":
            return self

        def first(self) -> dict[str, object]:
            return prior

    class VerifiedSession(_CaptureSession):
        def execute(self, statement: object, params: dict[str, Any] | None = None) -> _ScalarResult:
            result = super().execute(statement, params)
            sql = str(statement)
            if "source_order_line_id=:source_order_line_id" in sql and "for update" in sql:
                return cast(_ScalarResult, PriorResult())
            return result

    session = VerifiedSession()
    runner = _runner(session)
    runner._hotfix_unique_sample_item_id = lambda *_args: "item-a"  # type: ignore[method-assign]
    row = {
        "global_order_no": "synthetic-order",
        "global_purchase_time": str(int(datetime(2026, 9, 1, 16, tzinfo=CHINA_TZ).timestamp())),
        "store_id": "store-a",
        "status": 9,
        "amount_currency": "USD",
        "transaction_info": [{"order_total_amount": "0"}],
        "platform_info": [{"platform_code": "10008", "cancel_time": cancel_time}],
        "item_info": [
            {
                "order_item_no": "line-1",
                "platform_order_no": "synthetic-platform",
                "msku": "MSKU-1",
                "local_sku": observed_sku,
                "quantity": "1",
                "unit_price_amount": "10",
            }
        ],
    }
    if should_revoke:
        assert runner._write_sample_orders([row]) == 1
        sql, params = next(
            (sql, params) for sql, params in session.calls if "set cancel_time_raw=case" in sql
        )
        assert params is not None
        assert params["cancelled_rule"] == CANCELLED_VERIFIED_SAMPLE_RULE_VERSION
        assert params["item_id"] == "item-a"
        assert "is_cancelled=true,is_valid_sample=false" in sql
        assert "then cancel_time_raw else :cancel_time_raw end" in sql
        assert not any("insert into fact_walmart_sample_order_items" in s for s, _ in session.calls)
        assert any(
            "delete from fact_walmart_sample_order_items" in s
            and "sample_rule_version<>:cancelled_rule" in s
            for s, _ in session.calls
        )
    else:
        with pytest.raises(DataPagesMartInvariantError, match="DATA_PAGES_VERIFIED_SAMPLE_CHANGED"):
            runner._write_sample_orders([row])
        assert not any("set cancel_time_raw=case" in s for s, _ in session.calls)
