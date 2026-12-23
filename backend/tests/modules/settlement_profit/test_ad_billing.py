"""仅使用合成广告扣款与商品日报。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app.modules.settlement_profit.store_month.ad_billing import CHANNELS, WPA, Billing
from app.modules.settlement_profit.store_month.sources import AdReports
from tests.modules.settlement_profit.test_store_month_compute import P1, P2, bill

DAY = date(2026, 11, 2)
FIRST = date(2026, 10, 31)
DAYS = (FIRST, date(2026, 11, 1), DAY)
RAW = {
    "Transaction Description": WPA,
    "Period Start Date": "10/30/2026",
    "Period End Date": "11/02/2026",
    "Amount": "-6",
    "Transaction Posted Timestamp": "11/02/2026",
}
LINE = replace(bill(WPA, "-6"), posted_date=DAY)


def reports():
    return AdReports(
        spend=[(d, "A", "sp", D(2)) for d in DAYS]
        + [(DAY + timedelta(days=1), "B", "sv", D("1.23"))],
        covered={(d, k) for d in (*DAYS, DAY + timedelta(days=1)) for k in CHANNELS},
    )


def test_cross_month_and_unmatched():
    billing = Billing()
    billing.add_period(P1.key, [RAW])
    billing.add_bills({P1.key: [LINE]})
    assert billing.requested() == set(DAYS)
    window = {DAY: {P1.key}, DAY + timedelta(days=1): {P2.key}}
    assert billing.reconcile(window, reports()) == {d: {P1.key} for d in DAYS}
    assert billing.unmatched == {P2.key: {"sv": D("1.23")}}
    assert billing.matched[P1.key][0]["start"] == "2026-10-31"


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "duplicate",
        "overlap",
        "no_date",
        "inverted",
        "amount",
        "coverage",
        "unresolved",
        "currency",
        "double_charge",
        "other_store_key",
        "invalid",
        "credit",
    ],
)
def test_requires_unique_verified_cycle(problem):
    billing = Billing()
    raw = RAW.copy()
    ads = reports()
    row = LINE
    if problem == "overlap":
        billing.add_period(P2.key, [RAW])
    if problem == "no_date":
        del raw["Period Start Date"]
    if problem == "invalid":
        raw["Period End Date"] = "?"
    if problem == "inverted":
        raw["Period Start Date"] = "11/03/2026"
    if problem == "amount":
        ads.spend.pop(0)
    if problem == "coverage":
        ads.covered.remove((FIRST, "sb"))
    if problem == "unresolved":
        ads.issues[FIRST] = 1
    if problem == "currency":
        row = replace(row, currency_code="CNY")
    if problem == "other_store_key":
        row = replace(row, report_key=P2.key)
    if problem == "credit":
        raw["Transaction Description"] = WPA + " Credits"
    billing.add_period(
        P1.key, [] if problem == "missing" else [raw] * (2 if problem == "duplicate" else 1)
    )
    billing.add_bills({P1.key: [row] * (2 if problem == "double_charge" else 1)})
    assert not billing.reconcile({DAY: {P1.key}}, ads)
    assert billing.pending[P1.key] == (2 if problem == "double_charge" else 1)
    assert billing.unmatched[P1.key]["sp"] == 2


def test_same_day():
    billing = Billing()
    billing.add_period(P1.key, [{**RAW, "Period Start Date": "11/02/2026", "Amount": "-2"}])
    billing.add_bills({P1.key: [replace(LINE, amount=D(-2))]})
    assert billing.reconcile({}, reports()) == {DAY: {P1.key}}


def test_adjacent_payment_clears_unmatched_but_does_not_book_here():
    billing = Billing()
    billing.add_period(P1.key, [RAW])
    window = {FIRST: {P2.key}}
    billing.adjacent = billing.neighbors({P2.key}, window)
    assert billing.adjacent == {P1.key}
    billing.add_bills({P1.key: [LINE]})
    assert billing.reconcile(window, reports()) == {}
    assert not billing.unmatched and not billing.matched


def test_store_only_spend_counts_once_in_payment_and_in_unmatched_display():
    from uuid import UUID

    from app.modules.integration_sync.ad_store_attribution import StoreSpend

    billing = Billing()
    billing.add_period(P1.key, [{**RAW, "Amount": "-6.50"}])
    billing.add_bills({P1.key: [replace(LINE, amount=D("-6.50"))]})
    ads = reports()
    pending = DAY + timedelta(days=1)
    entry = StoreSpend(DAY, "sv", D("0.50"), "line", "direct", "adv", "one", UUID(int=1))
    ads.store_only = [entry, replace(entry, day=pending, source_line_hash="another")]
    assert billing.reconcile({pending: {P2.key}}, ads) == {d: {P1.key} for d in DAYS}
    assert billing.unmatched[P2.key]["sv"] == D("1.73")
    assert D(billing.matched[P1.key][0]["usd"]) == D("6.50")
