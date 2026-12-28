from decimal import Decimal as D

import pytest

from app.modules.base_data_linkage.replay_guard import check_wfs


def test_period_protection():
    k = ("shop", "item", "sku")
    row = dict(
        source_account_ref="a",
        business_date_la="2026-11-15",
        store_id="shop",
        item_id="item",
        msku="sku",
        wfs_fee_source="wfs_anomaly_period",
        sales_amount=D(16),
        sales_qty=D(2),
        wfs_fee_expected_unit_amount=D(3),
        cost_quantity=D(2),
        wfs_low_price_surcharge_amount=D(2),
        wfs_fee_currency_code="USD",
        wfs_fee_total_amount=D(12),
        wfs_fee_unit_amount=D(6),
    )
    normal = dict(
        row,
        wfs_fee_source="product_management",
        wfs_fee_total_amount=D(8),
        wfs_fee_unit_amount=D(4),
    )
    check_wfs([row], [dict(row, owner_ref="new")], {k: D(5)})
    check_wfs([row], [normal], {k: None})
    for new, rates in [
        (dict(normal, wfs_fee_total_amount=D(12)), {k: None}),
        (
            dict(
                row,
                wfs_low_price_surcharge_amount=D(4),
                wfs_fee_total_amount=D(14),
                wfs_fee_unit_amount=D(7),
            ),
            {k: D(5)},
        ),
        (normal, {}),
        (normal, {k: D(5)}),
        (row, {k: None}),
        (dict(row, wfs_fee_total_amount=D(14)), {k: D(5)}),
        (dict(row, wfs_fee_unit_amount=D(4)), {k: D(5)}),
        (row, {("other", "item", "sku"): D(5)}),
    ]:
        with pytest.raises(ValueError):
            check_wfs([row], [new], rates)
