from datetime import date
from decimal import Decimal as D
from unittest.mock import MagicMock

import pytest

from app.modules.integration_sync import (
    data_pages_business_rules,
    data_pages_business_rules_v2,
    data_pages_real_sync,
)
from app.modules.integration_sync import wfs_rebuild_guard as g


def test_history_rebuild(monkeypatch):
    from app.modules.base_data_linkage import release_policy

    monkeypatch.setattr(release_policy, "WFS_PERIOD_RELEASED", True)
    db = MagicMock()
    day = date(2026, 10, 1)
    args = (db, "a", day)
    result = db.execute.return_value.mappings.return_value
    row = dict(
        source_account_ref="a",
        business_date_la=day,
        store_id="s",
        item_id="i",
        msku="m",
        wfs_fee_source="wfs_anomaly_period",
        wfs_fee_currency_code="USD",
        sales_amount=D(18),
        sales_qty=D(2),
        cost_quantity=D(2),
        wfs_low_price_surcharge_amount=D(2),
        wfs_fee_expected_unit_amount=D(3),
        wfs_fee_unit_amount=D(6),
        wfs_fee_total_amount=D(12),
    )

    result.all.return_value = [row]
    rates = {}
    monkeypatch.setattr(g, "period_rates", lambda *a: rates)

    with pytest.raises(ValueError, match="WFS_HISTORY_MISSING"):
        g.snapshot(*args)

    runner = MagicMock(session=db, source_account_ref="a", business_date=day)

    with pytest.raises(ValueError, match="WFS_HISTORY_MISSING"):
        data_pages_business_rules_v2.DataPagesRealSyncRunner._refresh_daily_sales_mart(runner)

    assert not any("delete from" in str(c.args[0]).lower() for c in db.execute.call_args_list)

    rates[g.identity(row)] = D(5)
    previous, rates = g.snapshot(*args)
    g.verify(*args, previous, rates)

    normal = dict(
        row,
        wfs_fee_source="product_management",
        wfs_fee_unit_amount=D(4),
        wfs_fee_total_amount=D(8),
    )

    for wrong in (
        [],
        [normal],
        [dict(row, msku="other")],
        [row, row],
        [dict(row, wfs_fee_total_amount=D(14))],
    ):
        result.all.return_value = wrong
        with pytest.raises(ValueError):
            g.verify(*args, previous, rates)

    rates[g.identity(row)] = None
    result.all.return_value = [normal]
    g.verify(*args, previous, rates)


@pytest.mark.parametrize("module", [data_pages_real_sync, data_pages_business_rules])
@pytest.mark.parametrize("name", ["_refresh_daily_sales_mart", "_refresh_order_profit_mart"])
def test_legacy_cannot_delete_protected_rows(module, name):
    runner = MagicMock()
    runner.session.execute.return_value.mappings.return_value.all.return_value = [{}]

    with pytest.raises(ValueError, match="WFS_RATE_REQUIRES_V4"):
        getattr(module.DataPagesRealSyncRunner, name)(runner)

    assert not any(
        "delete from" in str(c.args[0]).lower() for c in runner.session.execute.call_args_list
    )
