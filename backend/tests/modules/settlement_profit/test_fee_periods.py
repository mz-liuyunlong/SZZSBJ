"""实际扣费归期，所有测试仅使用模拟数据。"""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

from app.modules.settlement_profit.store_month import fee_periods as fees
from app.modules.settlement_profit.store_month.compute import compute
from tests.modules.settlement_profit.test_store_month_compute import (
    P1,
    P2,
    WfsLineIn,
    bill,
    by_item,
    inputs,
)


def nov(day):
    return date(2026, 11, day)


def test_overlap_platform_window_and_cross_month_hold():
    windows = [(P1.key, nov(1), nov(14)), (P2.key, nov(14), nov(28))]
    for keys in [{P1.key}, {P2.key}, {P1.key, P2.key}]:
        assert fees.onsite_days(windows, keys)[nov(14)] == {P1.key, P2.key}
    plan = fees.FeePeriods(onsite=fees.onsite_days(windows, {P1.key, P2.key}))
    rows = inputs(
        periods=[replace(P1, start=nov(1), end=nov(13)), replace(P2, start=nov(12), end=nov(27))],
        fee_periods=plan,
        ads=[
            (nov(12), "1", "sp", D("502.34")),
            (nov(13), "1", "sv", D("11.56")),
            (nov(14), "1", "sv", D(7)),
            (nov(15), "1", "sp", D(4)),
        ],
    )
    out = compute(rows)
    assert out == compute(rows)
    assert by_item(out)["1", None]["settlement_profit_usd"] == D("-517.90")
    first, second = out.reconcile
    assert first.values["ad_vs_bill_usd"] == D("513.90")
    assert second.values["ad_vs_bill_usd"] == 4
    assert first.values["detail"]["ad_ambiguous_usd"] == {"2026-11-14:sv": "7"}
    assert "ads_overlapping_periods:1" in out.warnings


def test_invoice_cost_can_land_in_another_period_than_onsite():
    plan = fees.FeePeriods(onsite={nov(12): {P1.key}, nov(13): {P1.key}})
    daily = [(nov(12), "1", D("36.01")), (nov(13), "1", D("29.26"))]
    fees.match_sem(
        plan,
        {P1.key, P2.key},
        [fees.Charge(P1.key, nov(14), D("-36.01")), fees.Charge(P2.key, nov(15), D("-29.26"))],
        [fees.Receipt(day.replace(day=day.day + 2), day, day, -amount) for day, _, amount in daily],
        daily,
    )
    out = compute(inputs(periods=[P1, P2], sem=daily, fee_periods=plan))
    assert [r.values["ad_vs_bill_usd"] for r in out.reconcile] == [D("36.01"), D("29.26")]
    assert by_item(out)["1", None]["sem_usd"] == D("65.27")


def test_sem_rejects_duplicates_bad_dates_and_inconsistent_totals():
    c = fees.Charge(P1.key, nov(14), D("-10"))
    r = fees.Receipt(nov(14), nov(12), nov(12), D("-10"))
    for charges, receipts, amount in [
        ([c, replace(c, key=P2.key)], [r], 10),
        ([c], [r, r], 10),
        ([c], [replace(r, start=nov(13))], 10),
        ([c], [r], 9),
        ([c], [], 10),
    ]:
        plan = fees.FeePeriods()
        fees.match_sem(plan, {P1.key}, charges, receipts, [(nov(12), "1", D(amount))])
        assert not plan.sem
        assert plan.sem_pending == {P1.key: [(nov(14), -10)]}


def test_inbound_requires_unique_settlement_day_and_only_reconciles():
    plan = fees.FeePeriods(inbound={nov(27): {P1.key, P2.key}})
    values = dict(
        transaction_date=nov(27),
        fee_type="InboundTransportationFee",
        fee_source="settlement",
        report_key=P2.key,
        parent_line_id=None,
    )
    good = SimpleNamespace(**values)
    assert not fees.inbound_lines([good], plan)
    plan.inbound[nov(27)] = {P2.key}
    stale = SimpleNamespace(**{**values, "report_key": P1.key})
    other = SimpleNamespace(**{**values, "fee_source": "inbound"})
    child = SimpleNamespace(**{**values, "parent_line_id": "1"})
    assert fees.inbound_lines([stale, good, child, other], plan) == [good]
    charge = bill(fees.INBOUND, "-102.69", period=P2)
    detail = WfsLineIn("x", None, P2.key, "InboundTransportationFee", "1", None, D("-102.68"))
    out = compute(
        inputs(
            periods=[P2],
            bill_rows={P2.key: [charge]},
            inbound_wfs=[detail],
            settlement_wfs=[detail],
        )
    )
    assert not out.items
    assert out.reconcile[0].values["inbound_vs_bill_usd"] == D(".01")


def test_storage_without_own_detail_is_pending():
    rows = [bill("WFS StorageFee", x) for x in ("-527.06", "-586.40", "-579.67", "-588.31")]
    out = compute(inputs(bill_rows={P1.key: rows}))
    assert out.reconcile[0].values["pending_usd"] == D("-2281.44")
    assert not out.items
