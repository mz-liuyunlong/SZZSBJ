import inspect
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import Session

from app.modules.integration_sync import data_pages_business_rules_v2 as v2_module
from app.modules.integration_sync.data_pages_business_rules_v2 import (
    DAILY_SALES_V2_VERSION,
    DataPagesRealSyncRunner,
    _changed_order_fields,
    _cost_totals,
    _estimated_refund_sales_amount,
    _money_decimal,
    _net_commission_after_refund,
    _order_identity_hash,
)
from app.modules.product_management.daily_sales_costs import DailySalesCostResolution


def _integrity_runner() -> DataPagesRealSyncRunner:
    return DataPagesRealSyncRunner(
        session=cast(Session, object()),
        client=None,
        source_account_ref="synthetic",
        business_date=date(2026, 10, 16),
        page_size=20,
        campaign_type="SP",
        max_advertisers=1,
    )


def _synthetic_order(total: str, items: list[dict[str, object]]) -> dict[str, object]:
    return {
        "global_order_no": "order-synthetic",
        "global_purchase_time": str(
            int(datetime(2026, 10, 16, 12, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp())
        ),
        "store_id": "store-synthetic",
        "transaction_info": [{"order_total_amount": total}],
        "item_info": items,
    }


def test_paid_order_missing_line_id_is_failed_not_dropped() -> None:
    from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncError

    row = _synthetic_order("12", [{"quantity": "1"}])
    with pytest.raises(DataPagesRealSyncError, match="DATA_PAGES_ORDER_LINE_IDENTITY_MISSING"):
        _integrity_runner()._write_orders([row])


def test_zero_total_order_missing_line_id_is_quarantined() -> None:
    runner = _integrity_runner()
    assert runner._write_orders([_synthetic_order("0", [{"quantity": "1"}])]) == 0
    assert runner.summary.order_unresolved_rows == 1


def test_paid_order_missing_store_is_failed() -> None:
    from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncError

    row = _synthetic_order("12", [{"order_item_no": "one"}])
    row.pop("store_id")
    with pytest.raises(DataPagesRealSyncError, match="DATA_PAGES_ORDER_STORE_ID_MISSING"):
        _integrity_runner()._write_orders([row])


def test_paid_order_missing_item_list_is_failed() -> None:
    from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncError

    with pytest.raises(DataPagesRealSyncError, match="DATA_PAGES_ORDER_ITEMS_MISSING"):
        _integrity_runner()._write_orders([_synthetic_order("12", [])])


def test_zero_total_order_missing_items_is_counted() -> None:
    runner = _integrity_runner()
    assert runner._write_orders([_synthetic_order("0", [])]) == 0
    assert runner.summary.order_unresolved_rows == 1


def test_money_decimal_accepts_currency_formatted_zero() -> None:
    assert _money_decimal("$0.000000") == Decimal("0.000000")
    assert _money_decimal("USD 1,234.50") == Decimal("1234.50")
    assert _money_decimal("¥9.90") == Decimal("9.90")


def test_daily_sales_cost_totals_use_product_management_units_and_sales_qty() -> None:
    cost = DailySalesCostResolution(
        owner_ref="owner-a",
        purchase_cost_unit_cny=Decimal("14"),
        first_leg_cost_unit_cny=Decimal("7"),
        wfs_fee_unit_usd=Decimal("4.25"),
        storage_fee_unit_usd=Decimal("0.08"),
        exchange_rate=Decimal("7"),
        fx_date=None,
        fx_source="sku-pricing-defaults-v1",
        rule_version="sku-pricing-defaults-v1",
        calculation_status="ok",
        root_missing_codes=(),
    )

    purchase, first_leg, wfs, storage = _cost_totals(cost, Decimal("3"))

    assert purchase == Decimal("6")
    assert first_leg == Decimal("3")
    assert wfs == Decimal("12.75")
    assert storage == Decimal("0.24")


def test_daily_sales_uses_strict_triple_and_includes_sample_only_rows() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)

    assert "store_id+item_id+msku" in source
    assert "select business_date_la,source_account_ref,store_id,item_id,msku from sample" in source
    assert "gross_sales_qty" in source
    assert "sample_order_count" in source
    assert "sample_qty" in source
    assert "cost_quantity" in source
    assert "coalesce(sample.sample_qty,0)" in source
    assert "after_sales_refund_items" in source
    assert "purchase_time_at::date=:day" in source
    assert "provider_refund_amount" in source
    assert "avg_paid_sales_price_x_return_qty" in source
    assert "calculation_warnings_json" in source
    assert "return_rate_30d" in source
    assert "fact_walmart_wfs_fee_actual" not in source


def test_daily_sales_storage_fee_sql_matches_persisted_model_column() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)

    assert "storage_fee_estimated_total_amount=:storage_total" in source
    assert "storage_fee_expected_total_amount" not in source


def test_daily_sales_sales_amount_does_not_subtract_refunds() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)

    expected_sales_formula = (
        "greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0),0)"
    )
    assert expected_sales_formula in source
    assert (
        "greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0)"
        "-coalesce(r.provider_refund_amount,0),0)" not in source
    )
    assert (
        "greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0)"
        "-coalesce(r.refund_amount,0),0)" not in source
    )


def test_daily_sales_refund_truth_does_not_use_legacy_refund_chain() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)

    assert "after_sales_refund_items" in source
    assert "fact_walmart_refund_items" not in source
    assert "'refund_date_basis','purchase_time_at'" in source
    assert "dws_walmart_refund_business_amounts" not in source
    assert "REFUND_COMPLETED" not in source
    assert "purchaseTimeLocale" not in source


def test_daily_sales_uses_current_product_management_and_fact_backed_history() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)

    assert "at=effective_at" not in source
    assert "load_daily_sales_costs(" in source
    assert "business_date=self.business_date" in source
    assert "fact_walmart_sales_item_daily" in source
    assert "sales_history_7d_incomplete" in source
    assert "sales_history_30d_incomplete" in source
    legacy_history_query = (
        "from mart_daily_sales_item_day where source_account_ref=:account "
        "and business_date_la between"
    )
    assert legacy_history_query not in source


def test_rolling_return_rate_uses_refund_purchase_dates_without_timezone_conversion() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)

    assert "r.purchase_time_at::date between :start_day and :end_day" in source
    assert "sum(coalesce(r.return_qty,0)) return_qty" in source
    assert "fact_walmart_refund_items" not in source
    assert "interval '15 hours'" not in source
    assert "timezone(" not in source
    assert "sale_day.business_date_la=r.purchase_time_at::date" in source
    assert "sale_day.allocation_status='direct'" in source


def test_daily_sales_preserves_sample_sales_amount() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)

    assert "sum(coalesce(s.unit_price_amount,0)*coalesce(s.quantity,0)) sample_amount" in source
    assert "sample_amount=:sample_amount" not in source
    assert "sample_cost_amount" not in source


def test_daily_sales_profit_deducts_refund_sales_and_sem_spend_without_merging_ad_spend() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)
    order_profit_source = inspect.getsource(DataPagesRealSyncRunner._refresh_order_profit_mart)

    assert "m.sem_ad_spend_amount,m.commission_rate,m.commission_fee_amount" in source
    assert 'sem_ad_spend = _decimal(row["sem_ad_spend_amount"]) or Decimal("0")' in source
    assert "refund_amount = _estimated_refund_sales_amount" in source
    assert "net_commission = (" in source
    assert '- (refund_amount or Decimal("0"))' in source
    assert "- sem_ad_spend" in source
    assert "commission_fee_amount=:commission" in source
    assert "sum(coalesce(return_qty,0))" in order_profit_source
    assert "refund_loss_amount" in order_profit_source
    assert (
        "sum(coalesce(refund_amount,0) * (1 - coalesce(commission_rate,0)))" in order_profit_source
    )
    assert "sum(coalesce(ad_spend_amount,0))" in order_profit_source
    assert "sum(gross_profit_amount)" in order_profit_source


def test_order_profit_json_rollups_are_deterministically_ordered() -> None:
    source = inspect.getsource(DataPagesRealSyncRunner._refresh_order_profit_mart)

    assert "jsonb_agg(distinct item_id order by item_id)" in source
    assert "jsonb_agg(distinct store_id order by store_id)" in source


def test_refund_amount_uses_average_sales_price_and_return_qty() -> None:
    assert _estimated_refund_sales_amount(
        Decimal("40.00"),
        Decimal("4"),
        Decimal("2"),
    ) == Decimal("20.00")
    assert (
        _estimated_refund_sales_amount(
            Decimal("40.00"),
            Decimal("0"),
            Decimal("1"),
        )
        is None
    )
    assert _estimated_refund_sales_amount(
        Decimal("40.00"),
        Decimal("4"),
        Decimal("0"),
    ) == Decimal("0")


def test_daily_sales_profit_formula_returns_refunded_commission() -> None:
    sales = Decimal("10.00")
    refund_amount = _estimated_refund_sales_amount(
        sales,
        Decimal("1"),
        Decimal("1"),
    )
    assert refund_amount == Decimal("10.00")

    net_commission = _net_commission_after_refund(
        sales,
        refund_amount,
        Decimal("0.10"),
    )
    assert net_commission == Decimal("0.0000")

    gross_profit = sales - refund_amount - net_commission - Decimal("7.00")

    assert gross_profit == Decimal("-7.0000")


def test_daily_sales_calc_version_fits_persisted_varchar_64() -> None:
    assert DAILY_SALES_V2_VERSION.endswith("+sampleguard-v5+c1")
    assert len(DAILY_SALES_V2_VERSION) <= 64


def test_order_writer_uses_one_provider_line_identity_for_hash_and_persisted_id() -> None:
    """Prevent a mismatch when both provider line-number fields exist."""
    source = inspect.getsource(DataPagesRealSyncRunner._write_orders)
    assert 'line_id = _field(item, "order_item_no", "global_item_no", "id")' in source
    assert '"source_order_line_id": line_id' in source
    assert "_order_identity_hash(" in source
    assert '"source_order_line_id": line_id' in source
    assert '"store_id": store_id' in source
    assert "pg_advisory_xact_lock" in source
    assert ":source_line_hash,:canonical_identity_hash,true" in source
    assert "order by is_identity_current desc" in source
    assert "set synced_at=:synced_at" in source


def test_order_downstream_resolution_and_refund_matching_prefer_current_rows() -> None:
    resolution_source = inspect.getsource(DataPagesRealSyncRunner._resolve_order_items)
    refund_source = inspect.getsource(DataPagesRealSyncRunner._match_refund_order_line)

    assert "o.is_identity_current=true" in resolution_source
    assert "order by is_identity_current desc" in refund_source
    assert "current_rows or rows" in refund_source


def test_order_identity_is_scoped_by_account_store_order_and_line() -> None:
    base = _order_identity_hash("account-a", "store-a", "order-a", "line-a")
    assert base == _order_identity_hash("account-a", "store-a", "order-a", "line-a")
    assert base != _order_identity_hash("account-b", "store-a", "order-a", "line-a")
    assert base != _order_identity_hash("account-a", "store-b", "order-a", "line-a")
    assert base != _order_identity_hash("account-a", "store-a", "order-b", "line-a")
    assert base != _order_identity_hash("account-a", "store-a", "order-a", "line-b")


def test_order_conflict_snapshot_detects_mutable_fields_not_identity() -> None:
    prior = {
        "quantity": Decimal("1.0000"),
        "sales_revenue_amount": Decimal("0"),
        "order_status_raw": "created",
        "provider_item_id": "item-a",
    }
    observed = {
        **prior,
        "quantity": Decimal("2"),
        "sales_revenue_amount": Decimal("4.50"),
        "order_status_raw": "cancelled",
    }

    assert _changed_order_fields(prior, observed) == [
        "quantity",
        "order_status_raw",
        "sales_revenue_amount",
    ]


def test_order_snapshot_ignores_listing_resolved_item_id() -> None:
    prior = {
        "provider_item_id": None,
        "item_id": "listing-item-a",
        "item_id_resolution_source": "listing_local_sku_unique",
    }
    observed = {
        "provider_item_id": None,
        "item_id": None,
        "item_id_resolution_source": None,
    }

    assert _changed_order_fields(prior, observed) == []


def test_sample_mart_accepts_historical_v3_v5_and_owner_approved_raw() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)
    assert (
        "(:historical_sample_rule_version,:verified_sample_rule_version,"
        "'owner-approved-raw-zero-full-discount-v1')"
    ) in source
    assert "DATA_PAGES_SAMPLE_RULE_VERSION_UNSUPPORTED" in source
    assert "sample_disputed = sample_qty > gross_qty or sample_amount > gross_sales" in source
    assert "record_sample_dispute(" in source
    assert "if not sample_disputed" in source
    assert "sample_exceeds_salestat_pending_review" in source
    assert "sample_data_not_observed" in source
    assert "sample_verification_pending" in source


def test_daily_sales_sem_only_rows_are_attributed_once() -> None:
    """An SEM-only item is a MART key; ambiguous Listing identities stay reserved."""
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)
    assert "sem_resolved as (select sem.sem_date,sem.store_id,sem.item_id,l.msku," in source
    assert "select store_id,item_id,min(trim(msku)) msku" in source
    assert "where source_account_ref=:account and nullif(trim(msku),'') is not null" in source
    assert "group by store_id,item_id having count(distinct trim(msku))=1" in source
    assert "on l.store_id=sem.store_id and l.item_id=sem.item_id" in source
    assert "select sem_date,:account,store_id,item_id,msku from sem_resolved" in source
    assert "left join sem_resolved sem on sem.sem_date=k.business_date_la" in source
    assert "and sem.msku=k.msku" in source
    assert "reserve_unallocated_sem_lines(" in source
    assert "DATA_PAGES_SEM_SPEND_UNATTRIBUTED" in source
    assert "booked_sem + reserved_sem" in source
    assert "where r.csv_type='sem_daily'" in source


def test_daily_sales_sem_fee_remains_outside_walmart_ad_spend() -> None:
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)
    assert "coalesce(a.ad_spend,0),coalesce(sem.sem_ad_spend,0)" in source
    assert "- sem_ad_spend" in source
    assert "DATA_PAGES_DAILY_SALES_AD_SPEND_MISMATCH" in source


def test_operating_profit_refresh_uses_standard_wfs_with_low_price_surcharge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = MagicMock(spec=Session)
    captured = []
    source_reads = []
    from app.modules.warehouse_wfs import order_surcharge

    monkeypatch.setattr(v2_module.release_policy, "WFS_PERIOD_RELEASED", True)
    prices = [Decimal(9), Decimal(9)]
    monkeypatch.setattr(
        order_surcharge,
        "load_day",
        lambda *args: {("store-a", "item-a", "msku-a"): ([(Decimal(1), p) for p in prices], 2)},
    )
    cost = DailySalesCostResolution(
        owner_ref="owner-a",
        standard_item=True,
        purchase_cost_unit_cny=Decimal("7"),
        first_leg_cost_unit_cny=Decimal("3.5"),
        wfs_fee_unit_usd=Decimal("3"),
        storage_fee_unit_usd=Decimal("0.05"),
        exchange_rate=Decimal("7"),
        fx_date=None,
        fx_source="synthetic",
        rule_version="synthetic",
        calculation_status="ok",
        root_missing_codes=(),
    )
    row = {
        "id": "synthetic-row",
        "sales_currency_code": "USD",
        "store_id": "store-a",
        "item_id": "item-a",
        "msku": "msku-a",
        "local_sku": "TEST-SKU-ONE",
        "gross_sales_qty": 2,
        "gross_order_count": 2,
        "gross_sales_amount": 18,
        "sample_order_count": 0,
        "sample_qty": 0,
        "sample_amount": 0,
        "cost_quantity": 2,
        "return_qty": 0,
        "sales_qty": 2,
        "sales_amount": 18,
        "refund_amount": 0,
        "ad_spend_amount": 0,
        "sem_ad_spend_amount": 0,
        "commission_rate": Decimal("0.1"),
        "commission_fee_amount": Decimal("1.8"),
        "calculation_warnings_json": [],
    }

    def execute(statement, params=None):
        sql = str(statement)
        result = MagicMock()
        result.scalar_one.return_value = 0
        result.mappings.return_value.all.return_value = []
        if "from fact_walmart_wfs_fee_actual" in sql:
            source_reads.append(sql)
            result.mappings.return_value.all.return_value = [
                {
                    "store_id": "store-a",
                    "item_id": "item-a",
                    "msku": "msku-a",
                    "actual_fee": Decimal("100"),
                }
            ]
        elif "select m.id,m.store_id,m.item_id,m.msku,m.local_sku" in sql:
            result.mappings.return_value.all.return_value = [row]
        elif sql.startswith("update mart_daily_sales_item_day set owner_ref="):
            captured.append(params)
        return result

    session.execute.side_effect = execute
    monkeypatch.setattr(v2_module, "load_daily_sales_costs", lambda *a, **k: {"TEST-SKU-ONE": cost})
    monkeypatch.setattr(v2_module, "normalize_sku_key", lambda value: value)
    monkeypatch.setattr(v2_module, "load_sem_day_source", lambda *a, **k: None)
    monkeypatch.setattr(v2_module, "sem_mart_insert_statement", lambda stmt, source: stmt)
    monkeypatch.setattr(v2_module, "reset_sample_dispute_current", lambda *a, **k: None)
    monkeypatch.setattr(v2_module, "mark_isolated_sample_finance", lambda *a, **k: None)
    monkeypatch.setattr(v2_module, "reserve_unallocated_sem_lines", lambda *a, **k: Decimal("0"))
    monkeypatch.setattr(v2_module, "_row_count", lambda *a, **k: 1)
    runner = _integrity_runner()
    runner.session = session

    assert runner._refresh_daily_sales_mart() == 1
    assert not source_reads
    assert len(captured) == 1
    values = captured[0]
    assert values["wfs_expected_unit"] == Decimal("3")
    assert values["wfs_expected_total"] == Decimal("6")
    assert values["wfs_low_price_surcharge"] == Decimal("2")
    assert values["wfs_total"] == Decimal("8")
    assert values["wfs_actual_total"] is None
    assert values["wfs_source"] == "product_management"
    assert values["gross_profit"] == Decimal("5.1")

    # Real daily update parameters, including repeats and cost-only changes.
    from dataclasses import replace

    monkeypatch.setattr(
        v2_module,
        "active_rates",
        lambda *_: {
            ("store-a", "item-a", "msku-a"): Decimal("5"),
        },
    )
    for standard, purchase, expected in [
        ("3", "7", "1.1"),
        ("4", "14", "-0.9"),
        ("4", "14", "-0.9"),
    ]:
        cost = replace(
            cost, wfs_fee_unit_usd=Decimal(standard), purchase_cost_unit_cny=Decimal(purchase)
        )
        runner._refresh_daily_sales_mart()
        saved = captured[-1]
        assert saved["wfs_expected_unit"] == Decimal(standard)
        assert saved["wfs_total"] == Decimal("12")
        assert saved["wfs_unit"] == Decimal("6")
        assert saved["gross_profit"] == Decimal(expected)
        assert saved["wfs_source"] == "wfs_anomaly_period"
        assert saved["wfs_actual_total"] is None

    # USD 8 and USD 10 have the same aggregate revenue as two USD 9 orders.
    prices[:] = [Decimal(8), Decimal(10)]
    for _ in range(2):
        runner._refresh_daily_sales_mart()
        assert captured[-1]["wfs_low_price_surcharge"] == Decimal(1)
        assert captured[-1]["wfs_total"] == Decimal(11)
        assert captured[-1]["gross_profit"] == Decimal("0.1")
    prices[:] = [Decimal(9), Decimal(9)]

    # A confirmed nonstandard WFS rate on the same two USD 9 sales has no add-on.
    from types import SimpleNamespace

    from app.modules.warehouse_wfs.operating_rates import PeriodRates

    periods = PeriodRates(
        [
            SimpleNamespace(
                store_id="store-a",
                item_id="item-a",
                msku="msku-a",
                charged_base=Decimal(5),
                standard_base=Decimal(3),
                low_price_applicable=False,
            )
        ]
    )
    monkeypatch.setattr(v2_module, "active_rates", lambda *_: periods)
    runner._refresh_daily_sales_mart()
    assert captured[-1]["wfs_total"] == Decimal("10")
    assert captured[-1]["wfs_low_price_surcharge"] == Decimal("0")
    assert captured[-1]["gross_profit"] == Decimal("1.1")

    # Daily refresh and a scoped replay must both adopt newly covered paid lines.
    monkeypatch.setattr(v2_module, "active_rates", lambda *_: {})
    row.update(
        sales_qty=3, cost_quantity=3, gross_sales_qty=3, sales_amount=30, gross_sales_amount=30
    )
    monkeypatch.setattr(
        order_surcharge,
        "load_day",
        lambda *a: {
            ("store-a", "item-a", "msku-a"): ([(Decimal(1), p) for p in prices], 3, Decimal(3))
        },
    )
    for amounts, expected in [([8], 1), ([8, 9], 2), ([8, 9, 13], 2), ([10, 10, 10], 0)]:
        prices[:] = [Decimal(p) for p in amounts]
        runner._refresh_daily_sales_mart()
        assert captured[-1]["wfs_low_price_surcharge"] == expected
    monkeypatch.setattr(v2_module.release_policy, "WFS_PERIOD_RELEASED", False)
    monkeypatch.setattr(order_surcharge, "load_day", lambda *a: pytest.fail("order prices paused"))
    monkeypatch.setattr(v2_module, "active_rates", lambda *a: pytest.fail("period rates paused"))
    runner._refresh_daily_sales_mart()
    assert captured[-1]["wfs_low_price_surcharge"] == 0


def test_wfs_experimental_cost_path_preserves_main_stop_loss() -> None:
    import ast
    import textwrap

    from app.modules.base_data_linkage.release_policy import ACTUAL_WFS_SALES_DATE_RELEASED

    assert ACTUAL_WFS_SALES_DATE_RELEASED is False
    source = inspect.getsource(
        DataPagesRealSyncRunner._refresh_daily_sales_mart
    ) + inspect.getsource(DataPagesRealSyncRunner._cost_rows)
    assert "fact_walmart_wfs_fee_actual" not in source
    assert "sum(actual_fee_amount)" not in source
    tree = ast.parse(textwrap.dedent(source))
    gates = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "ACTUAL_WFS_SALES_DATE_RELEASED"
    ]
    assert len(gates) == 2
    for name in ("load_actual_sales_costs", "compose_wfs_cost"):
        matching = [
            gate
            for gate in gates
            if any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == name
                for stmt in gate.body
                for child in ast.walk(stmt)
            )
        ]
        assert len(matching) == 1
        assert not any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == name
            for stmt in matching[0].orelse
            for child in ast.walk(stmt)
        )
    assert any(
        isinstance(stmt, ast.Assign)
        and isinstance(stmt.value, ast.Dict)
        and not stmt.value.keys
        and any(
            isinstance(target, ast.Name) and target.id == "actual_wfs_map"
            for target in stmt.targets
        )
        for gate in gates
        for stmt in gate.orelse
    )
