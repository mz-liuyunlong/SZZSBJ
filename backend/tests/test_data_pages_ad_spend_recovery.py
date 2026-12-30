from collections import namedtuple
from decimal import Decimal
from unittest.mock import Mock

import pytest

from app.modules.integration_sync.data_pages_ad_spend_recovery import (
    recover_standard_ad_spend,
)


def _result(value):
    result = Mock()
    result.scalar_one.return_value = value
    result.one.return_value = value
    return result


def _spend_partition(*rows):
    partition = namedtuple("Partition", "sid iid has_sku amount advertiser_id ad_type")
    result = Mock()
    result.all.return_value = [partition(*row, "a", "sp") for row in rows]
    return result


def _assert_lock(session):
    call = session.execute.call_args_list[0]
    assert "pg_advisory_xact_lock" in str(call.args[0])
    assert call.args[1] == {"key": "data-pages-sem-mart:account"}


def test_recovery_updates_daily_and_profit_only_when_totals_agree():
    session = Mock()
    session.execute.side_effect = [
        _result(None),  # account transaction lock
        _result(0),  # no ambiguous Daily Sales business keys
        _result(285),
        _result(6185),
        _spend_partition(("s", "1", True, Decimal("2020.51"))),
        _spend_partition(),  # no disputed paid batches
        _result(False),  # all source keys and cost markers checked
        _result(None),  # update Daily Sales SP spend
        _result(None),  # reconcile Daily Sales profit, margin and ROI
        _result(None),  # roll up SKU-day SP spend and profit
        _result((Decimal("2020.51"), Decimal("2020.51"), Decimal("2020.51"))),
    ]
    assert recover_standard_ad_spend(session, "account", "2026-10-29") == Decimal("2020.51")
    sql = [str(call.args[0]).lower() for call in session.execute.call_args_list]
    _assert_lock(session)
    assert len(sql) == 11
    assert "has_sku" in sql[4]
    assert "fact_walmart_ad_item_sp_daily" in sql[4]
    assert "missing_cost_codes_json" in sql[6]
    assert "fact_walmart_ad_item_sp_daily" in sql[-1]
    sql = sql[1:5] + sql[7:]
    assert len(sql) == 8
    assert "update mart_daily_sales_item_day" in sql[4]
    assert "update mart_daily_sales_item_day" in sql[5]
    assert "gross_profit_amount = e.profit" in sql[5]
    assert "gross_margin = e.margin" in sql[5]
    assert "roi = e.roi" in sql[5]
    assert "update mart_order_profit_sku_day" in sql[6]
    assert "gross_profit_amount = e.profit" in sql[6]
    assert "source_account_ref=:account" in sql[4]
    assert "business_date_la = :day" in sql[6]
    assert "insert into" not in " ".join(sql)
    assert "delete from" not in " ".join(sql)


def test_recovery_refuses_ambiguous_mart_keys():
    session = Mock()
    session.execute.side_effect = [_result(None), _result(1)]
    with pytest.raises(ValueError, match="DUPLICATE_MART_KEYS"):
        recover_standard_ad_spend(session, "account", "2026-10-29")
    _assert_lock(session)
    assert session.execute.call_count == 2


def test_recovery_refuses_missing_daily_sales():
    session = Mock()
    session.execute.side_effect = [_result(None), _result(0), _result(0)]
    with pytest.raises(ValueError, match="MART_MISSING"):
        recover_standard_ad_spend(session, "account", "2026-10-29")
    _assert_lock(session)
    assert session.execute.call_count == 3


def test_recovery_refuses_inconsistent_profit_rollup():
    session = Mock()
    session.execute.side_effect = [
        _result(None),  # account transaction lock
        _result(0),
        _result(285),
        _result(6185),
        _spend_partition(("s", "1", True, Decimal("2020.51"))),
        _spend_partition(),  # no disputed paid batches
        _result(False),  # all source keys and cost markers checked
        _result(None),  # update Daily Sales SP spend
        _result(None),  # reconcile Daily Sales profit, margin and ROI
        _result(None),  # roll up SKU-day SP spend and profit
        _result((Decimal("2020.51"), Decimal("2020.51"), Decimal("0"))),
    ]
    with pytest.raises(ValueError, match="PROFIT_ROLLUP_MISMATCH"):
        recover_standard_ad_spend(session, "account", "2026-10-29")
    _assert_lock(session)
    assert session.execute.call_count == 11


def test_recovery_refuses_missing_source_snapshot():
    session = Mock()
    session.execute.side_effect = [_result(None), _result(0), _result(285), _result(0)]
    with pytest.raises(ValueError, match="SOURCE_MISSING"):
        recover_standard_ad_spend(session, "account", "2026-10-29")
    _assert_lock(session)
    assert session.execute.call_count == 4


@pytest.mark.parametrize(
    "store,item,sku", [("s", "2", False), (None, "2", True), ("s", None, True)]
)
def test_recovery_stops_before_writing_when_any_charge_is_unassigned(store, item, sku):
    session = Mock()
    session.execute.side_effect = [
        _result(None),
        _result(0),
        _result(1),
        _result(2),
        _spend_partition(("s", "1", True, Decimal("10")), (store, item, sku, Decimal("0.01"))),
    ]
    with pytest.raises(ValueError, match="PENDING_ALLOCATION"):
        recover_standard_ad_spend(session, "account", "2026-10-29")
    _assert_lock(session)
    assert session.execute.call_count == 5
    assert all(
        "update " not in str(call.args[0]).lower() for call in session.execute.call_args_list
    )
