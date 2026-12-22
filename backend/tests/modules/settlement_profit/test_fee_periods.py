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
        assert fees.offsite_days(windows, keys)[nov(14)] == {P1.key, P2.key}
    plan = fees.FeePeriods(offsite=fees.offsite_days(windows, {P1.key, P2.key}))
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


def test_invoice_cost_can_land_in_another_period_than_offsite():
    plan = fees.FeePeriods(offsite={nov(12): {P1.key}, nov(13): {P1.key}})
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


def test_platform_boundary_owned_once_even_when_months_recalculated_separately():
    windows = [
        ("prev", date(2026, 10, 17), date(2026, 10, 31)),
        ("first", date(2026, 10, 31), nov(14)),
        ("last", nov(14), nov(28)),
        ("fallback", nov(26), date(2026, 12, 11)),
    ]
    official = {"prev", "first", "last"}
    months = [
        fees.offsite_days(windows, keys, platform=official)
        for keys in ({"prev"}, {"first", "last"}, {"fallback"})
    ]
    prev, current, nxt = months
    assert date(2026, 10, 31) in prev and date(2026, 10, 31) not in current
    assert current[nov(14)] == {"first"}
    for day in [nov(26), nov(27), nov(28)]:
        assert current[day] == {"last"} and day not in nxt
    assert not (current.keys() & nxt.keys())
    assert len(current) == 28
    assert current == fees.offsite_days(windows[::-1], {"first", "last"}, platform=official)


def test_overlap_does_not_make_verified_zero_sb_missing():
    windows = [(P1.key, nov(1), nov(2)), (P2.key, nov(1), nov(2))]
    plan = fees.FeePeriods(offsite=fees.offsite_days(windows, {P1.key}, platform={P1.key, P2.key}))
    from tests.modules.settlement_profit.test_store_month_compute import line

    data = inputs(
        fee_periods=plan,
        order_lines=[line("1", "20", "0")],
        ad_covered={(nov(1), "sb"), (nov(2), "sb"), (nov(1), "sv"), (nov(2), "sv")},
        ads=[(nov(1), "1", "sv", D("2"))],
    )
    result = compute(data)
    detail = result.reconcile[0].values["detail"]
    assert detail["ad_ambiguous_usd"] == {"2026-11-01:sv": "2"}
    assert "sb" not in detail["ad_period_coverage_gaps"]
    assert "ad_sb_no_source" not in result.items[0].values["data_gaps"]
    assert "ad_sv" in result.items[0].values["data_gaps"]
    assert detail["ad_spend_by_type"]["sb"] == "0"
    data.ad_covered.remove((nov(2), "sb"))
    assert "ad_sb_no_source" in compute(data).items[0].values["data_gaps"]


def test_sem_one_day_inversion_requires_settlement_and_unique_exact_evidence():
    c1 = fees.Charge(P1.key, nov(18), D("-53.57"))
    c2 = fees.Charge(P1.key, nov(19), D("-64.41"))
    r1 = fees.Receipt(nov(18), nov(17), nov(16), c1.amount, "SETTLEMENT")
    r2 = fees.Receipt(nov(19), nov(17), nov(17), c2.amount, "SETTLEMENT")
    daily = [(nov(16), "1", D("53.57")), (nov(17), "1", D("64.41"))]
    for receipts in [[r1, r2], [r2, r1]]:
        plan = fees.FeePeriods()
        fees.match_sem(plan, {P1.key}, [c1, c2], receipts, daily)
        assert plan.sem == {nov(16): P1.key, nov(17): P1.key}
        assert not plan.sem_pending
        result = compute(inputs(sem=daily, fee_periods=plan))
        assert result.reconcile[0].values["detail"]["sem_corrected_dates"] == ["2026-11-16"]
        assert result.items[0].values["sem_usd"] == D("117.98")
    for receipts in [
        [replace(r1, payment_mode="CARD")],
        [replace(r1, start=nov(18))],
        [r1, r1],
        [r1, replace(r2, end=nov(16))],
    ]:
        plan = fees.FeePeriods()
        fees.match_sem(plan, {P1.key}, [c1], receipts, daily)
        assert not plan.sem and plan.sem_pending
    for charges, rows in [([c1, c1], daily), ([c1], []), ([c1], [(nov(16), "1", D("53.56"))])]:
        plan = fees.FeePeriods()
        fees.match_sem(plan, {P1.key}, charges, [r1], rows)
        assert not plan.sem and plan.sem_pending
