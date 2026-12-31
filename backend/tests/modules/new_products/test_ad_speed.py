from datetime import UTC, date, datetime, timedelta

from app.modules.new_products.ad_speed import _start, campaign_day, load_speed, speed_facts
from app.modules.new_products.evaluation_workflow import _ready
from app.modules.new_products.testing_profit_projection import attach_testing_profit_facts

START = date(2026, 11, 27)
CUTOFF = date(2026, 12, 10)


def test_name_suffix_year_rollover_and_invalid_dates():
    cutoff = date(2027, 1, 3)
    assert campaign_day("SKU-12.31", cutoff, cutoff) == date(2026, 12, 31)
    assert campaign_day("SKU-1.2 ", date(2026, 12, 31), cutoff) == date(2027, 1, 2)
    assert campaign_day("SKU-2025.12.11", cutoff, cutoff) == date(2025, 12, 11)
    for name in ("SKU-2.29", "SKU-1.4", "SKU-12.11-copy", "SKU-123.11", "SKU", None):
        assert campaign_day(name, cutoff, cutoff) is None


def test_explicit_enabled_timestamp_or_first_detection_la():
    seen = datetime(2026, 11, 30, 7, tzinfo=UTC)
    assert _start(seen, "2026-11-28T07:59:59Z") == (START, "exact")
    assert _start(None, "2026-11-28T07:59:59Z", seen) == (START, "exact")
    assert _start(None, "invalid", seen) is None
    for raw in (None, "invalid", "2026-12-02T00:00:00Z", "2026-11-27"):
        assert _start(seen, raw) == (date(2026, 11, 29), "observed")


def test_speed_independent_of_lifetime_first_order_and_trust():
    rows = [dict(day=START + timedelta(days=i), order_count=1, sales_qty=1) for i in (3, 13)]
    facts = speed_facts((START, "observed"), CUTOFF, rows, True)
    facts.update(first_wfs_available_date_la="2026-11-17", valid_orders_14d=21)
    attach_testing_profit_facts(facts, dict(status="scored", first_order_date="2026-11-20"))
    assert facts["first_order_day"] == 4
    assert facts["effective_orders_14d"] == 2
    assert facts["speed_elapsed_days"] == 14
    assert facts["valid_orders_14d"] == 21
    assert facts["first_order_date"] == "2026-11-20"


def test_pending_missing_and_incomplete_speed_window():
    assert speed_facts(None, CUTOFF, [], True)["effective_orders_14d"] is None
    assert speed_facts((START, "exact"), CUTOFF, [], False)["effective_orders_14d"] is None
    assert speed_facts((START, "exact"), CUTOFF, [], True)["effective_orders_14d"] == 0
    facts = speed_facts((START, "exact"), START, [], True)
    assert not _ready({"facts": facts}, {}, 1)[0]


def test_earliest_per_store_and_resume():
    class Rows(list):
        def mappings(self):
            return self

    class Source:
        def execute(self, query, params):
            if "mart_daily_sales_item_day" in str(query):
                return Rows()
            return Rows(
                dict(
                    account="a",
                    store="s",
                    item="i",
                    seen=datetime(2026, 12, d, 12, tzinfo=UTC),
                    exact_time=None,
                )
                for d in (7, 2)
            )

    class Target:
        def execute(self, query, params):
            return Rows(
                [dict(account="a", store="s", item="i", day=START.isoformat(), origin="observed")]
            )

    keys = [("a", "s", "i"), ("a", "other", "i")]
    result = load_speed(Source(), Target(), keys, CUTOFF, {k[:2]: CUTOFF for k in keys})
    assert result[keys[0]]["speed_start_la"] == START
    assert result[keys[1]]["speed_start_source"] == "pending"
