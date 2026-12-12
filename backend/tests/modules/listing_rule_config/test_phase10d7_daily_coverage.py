from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.integration_sync.listing_daily_coverage import (
    ADS,
    COVERAGE_EVENT,
    REFUND_PENDING,
    REFUND_VALIDATED,
    REFUNDS,
    SALES,
    completed_receipt,
    coverage_days,
    start_receipt,
)

END = date(2026, 12, 9)
START = END - timedelta(days=2)
DAYS = [START, START + timedelta(days=1), END]


def runner(day=END, **changes):
    values = dict(
        business_date=day,
        store_ids=("s1", "s2"),
        advertiser_ids=("a1",),
        max_advertisers=2,
        campaign_type="SP",
        summary=SimpleNamespace(
            sales_unallocated_rows=0,
            order_unresolved_rows=0,
            sample_unresolved_rows=0,
            ad_unresolved_rows=0,
            ad_unresolved_positive_spend=Decimal(0),
            return_permission_403=False,
            refund_unresolved_rows=0,
        ),
    )
    values.update(changes)
    return SimpleNamespace(**values)


def receipt(lane, day=END, **changes):
    return lane, COVERAGE_EVENT, completed_receipt(lane, runner(day, **changes))


def days(rows, store="s1"):
    return coverage_days(rows, store=store, start=START, cutoff=END)


def full():
    return [receipt(lane, day) for day in DAYS for lane in (SALES, ADS, REFUNDS)]


def test_absence_is_not_coverage():
    assert days([]) == (frozenset(), frozenset())


def test_three_complete_lanes_cover_exact_days_and_store():
    assert days(full()) == (frozenset(DAYS), frozenset(DAYS))
    assert days(full(), store="other") == (frozenset(), frozenset())


def test_sales_only_does_not_certify_finance():
    assert days([receipt(SALES)]) == (frozenset({END}), frozenset())


def test_latest_started_attempt_invalidates_old_receipt():
    rows = full() + [(SALES, COVERAGE_EVENT, start_receipt(END))]
    assert END not in days(rows)[0]
    assert END not in days(rows)[1]
    assert END in days(rows + [receipt(SALES)])[1]


def test_ads_truncation_invalidates_finance_not_sales():
    rows = full() + [receipt(ADS, advertiser_ids=("a1", "a2", "a3"))]
    assert END in days(rows)[0]
    assert END not in days(rows)[1]


def test_missing_refund_event_day_blocks_earlier_purchase_finance():
    rows = [
        r for r in full() if not (r[0] == REFUNDS and r[2]["business_date"] == DAYS[1].isoformat())
    ]
    assert days(rows)[1] == frozenset({END})


def test_pending_affected_purchase_day_not_zero_until_validated():
    payload = {"business_date": START.isoformat()}
    rows = full() + [(REFUNDS, REFUND_PENDING, payload)]
    assert START not in days(rows)[1]
    assert START in days(rows + [(REFUNDS, REFUND_VALIDATED, payload)])[1]


@pytest.mark.parametrize(
    "field", ["sales_unallocated_rows", "order_unresolved_rows", "sample_unresolved_rows"]
)
def test_unresolved_sale_identity_never_certified(field):
    r = runner()
    setattr(r.summary, field, 1)
    assert completed_receipt(SALES, r)["phase"] == "incomplete"


def test_sample_conflict_not_certified():
    assert completed_receipt(SALES, runner(), sample_conflicted=True)["phase"] == "incomplete"


def test_refund_denied_not_certified():
    r = runner()
    r.summary.return_permission_403 = True
    assert completed_receipt(REFUNDS, r)["phase"] == "incomplete"
