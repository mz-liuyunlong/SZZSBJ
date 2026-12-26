from datetime import date
from decimal import Decimal

import pytest

from app.modules.base_data_linkage.replay_guard import (
    ERROR,
    PROTECTED,
    ROLLUP_AMOUNTS,
    assert_profit_rollup,
    assert_protected_daily,
)

DAY = date(2020, 1, 1)


def daily(item="a", sku="sku", **updates):
    row = dict.fromkeys(PROTECTED, Decimal(0))
    row.update(dict.fromkeys(ROLLUP_AMOUNTS, Decimal(0)))
    row.update(
        source_account_ref="one",
        business_date_la=DAY,
        store_id="store",
        item_id=item,
        msku=item,
        local_sku=sku,
        gross_profit_amount=Decimal(0),
    )
    row.update(updates)
    return row


def order(sku="sku", **updates):
    row = dict.fromkeys(ROLLUP_AMOUNTS, Decimal(0))
    row.update(
        source_account_ref="one",
        business_date_la=DAY,
        local_sku=sku,
        gross_profit_amount=Decimal(0),
    )
    row.update(updates)
    return row


def test_cost_and_owner_change_allowed():
    assert_protected_daily(
        [daily()], [daily(purchase_cost_total_usd=Decimal(5), owner_ref="new", local_sku="new")]
    )


@pytest.mark.parametrize(
    "field",
    [
        "sales_qty",
        "gross_sales_amount",
        "sample_qty",
        "refund_amount",
        "ad_spend_amount",
        "sem_ad_spend_amount",
        "wfs_fee_actual_total_amount",
        "purchase_cost_actual_total_usd",
    ],
)
def test_protected_values_cannot_change(field):
    with pytest.raises(ValueError, match=ERROR):
        assert_protected_daily([daily()], [daily(**{field: Decimal(1)})])


def test_null_is_not_zero():
    with pytest.raises(ValueError, match=ERROR):
        assert_protected_daily([daily(refund_amount=None)], [daily()])


def test_missing_and_extra_rows_rejected():
    with pytest.raises(ValueError, match=ERROR):
        assert_protected_daily([daily()], [])
    with pytest.raises(ValueError, match=ERROR):
        assert_protected_daily([], [daily()])


def test_no_offsetting_spend_changes():
    with pytest.raises(ValueError, match=ERROR):
        assert_protected_daily(
            [daily("a", ad_spend_amount=Decimal(2)), daily("b")],
            [daily("a"), daily("b", ad_spend_amount=Decimal(2))],
        )


def test_duplicate_key_rejected():
    with pytest.raises(ValueError, match=ERROR):
        assert_protected_daily([daily(), daily()], [daily()])


def test_cross_account_rejected():
    with pytest.raises(ValueError, match=ERROR):
        assert_protected_daily([daily()], [daily(source_account_ref="two")])


def test_profit_rollup_matches_new_sku_membership():
    assert_profit_rollup(
        [daily("a", "new", sales_qty=Decimal(2)), daily("b", "new", sales_qty=Decimal(3))],
        [order("new", sales_qty=Decimal(5))],
    )


def test_profit_rollup_rejects_wrong_sku():
    with pytest.raises(ValueError, match=ERROR):
        assert_profit_rollup([daily()], [order("wrong")])


def test_profit_rollup_rejects_wrong_cost():
    with pytest.raises(ValueError, match=ERROR):
        assert_profit_rollup([daily(first_leg_cost_total_usd=Decimal(2))], [order()])


def test_profit_rollup_rejects_null_lost():
    with pytest.raises(ValueError, match=ERROR):
        assert_profit_rollup([daily("a", gross_profit_amount=None), daily("b")], [order()])
    assert_profit_rollup([daily(gross_profit_amount=None)], [order(gross_profit_amount=None)])


def test_profit_rollup_rejects_wrong_profit():
    with pytest.raises(ValueError, match=ERROR):
        assert_profit_rollup([daily(gross_profit_amount=Decimal(2))], [order()])


def test_empty_scope():
    assert_protected_daily([], [])
    assert_profit_rollup([], [])
