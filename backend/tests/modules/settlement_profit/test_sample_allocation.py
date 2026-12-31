from datetime import date
from decimal import Decimal as D

from app.modules.settlement_profit.models import SampleFeeEntry
from app.modules.settlement_profit.store_month.compute import ItemOut, ReconcileOut, StoreMonthOut
from app.modules.settlement_profit.store_month.sample_allocation import allocate, split


def test_samples_use_all_periods_before_filtering_and_preserve_bills():
    def money(sales):
        return dict(
            sales_usd=D(sales),
            refund_usd=D("-50"),
            settlement_profit_usd=D(200),
            settlement_profit_cny=D(1400),
        )

    def period(name, amounts):
        rows = [dict(item_id=k, msku=k, **money(s)) for k, s in zip("ABC", amounts, strict=True)]
        return ReconcileOut(
            name,
            dict(
                diff_usd=0,
                bill_total_usd=D(500),
                detail=dict(
                    period_items_v1=rows, store_profit=dict(profit_usd="600", profit_cny="4200")
                ),
            ),
        )

    out = StoreMonthOut(
        [ItemOut(k, k, money(s)) for k, s in zip("ABC", [500, 500, 0], strict=True)],
        [],
        [period("p1", [300, 100, 0]), period("p2", [200, 400, 0])],
        [],
    )
    entry = SampleFeeEntry(
        version=1, amount=D("100"), currency_code="USD", bill_month=date(2026, 11, 1)
    )
    allocate(out, entry, D("7"))
    assert [r.values["sample_fee_usd"] for r in out.items] == [-50, -50, 0]
    for r, amounts in zip(out.reconcile, [[-30, -10, 0], [-20, -40, 0]], strict=True):
        detail = r.values["detail"]
        assert [D(i["sample_fee_usd"]) for i in detail["period_items_v1"]] == amounts
        assert D(detail["store_profit"]["profit_usd"]) == 600 + sum(amounts)
        assert D(detail["store_profit"]["profit_cny"]) == 4200 + 7 * sum(amounts)
        assert r.values["bill_total_usd"] == 500 and r.values["diff_usd"] == 0
    assert sum(r.values["settlement_profit_usd"] for r in out.items) == 500


def test_sample_tail_is_deterministic():
    weights = dict.fromkeys("ABC", D(1))
    monthly, periods = split(D("0.0123"), weights, {k: {"p": D(1)} for k in weights})
    assert sum(monthly.values()) == sum(periods.values()) == D("-0.0123")
    assert monthly == {"A": D("-0.01"), "B": 0, "C": D("-0.0023")}
