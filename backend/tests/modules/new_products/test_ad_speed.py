from datetime import date, timedelta

from app.modules.new_products.ad_speed import speed_facts
from app.modules.new_products.evaluation_workflow import _ready
from app.modules.new_products.testing_profit_projection import attach_testing_profit_facts

START = date(2026, 11, 27)
CUTOFF = date(2026, 12, 10)


def test_speed_independent_of_lifetime_first_order_and_trust():
    rows = [dict(day=START + timedelta(days=i), order_count=1, sales_qty=1) for i in (3, 13)]
    facts = speed_facts(START, CUTOFF, rows, True)
    facts.update(first_wfs_available_date_la="2026-11-17", valid_orders_14d=21)
    attach_testing_profit_facts(facts, dict(status="scored", first_order_date="2026-11-20"))
    assert facts["speed_start_source"] == "campaign_start"
    assert facts["first_order_day"] == 4
    assert facts["effective_orders_14d"] == 2
    assert facts["speed_elapsed_days"] == 14
    assert facts["valid_orders_14d"] == 21
    assert facts["first_order_date"] == "2026-11-20"


def test_pending_missing_and_incomplete_speed_window():
    assert speed_facts(None, CUTOFF, [], True)["effective_orders_14d"] is None
    assert speed_facts(START, CUTOFF, [], False)["effective_orders_14d"] is None
    assert speed_facts(START, CUTOFF, [], True)["effective_orders_14d"] == 0
    facts = speed_facts(START, START, [], True)
    assert not _ready({"facts": facts}, {}, 1)[0]
