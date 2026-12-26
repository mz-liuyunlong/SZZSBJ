from datetime import date
from unittest.mock import MagicMock

import pytest

from app.modules.base_data_linkage.queue import ImpactScope
from app.modules.base_data_linkage.scoped import ROLL, scope


def test_scoped():
    s = ImpactScope(
        store_ids=("S",), item_ids=("I",), sku_aliases=("M",), date_from=date(2026, 1, 1)
    )
    p = dict(source_kind="wfs_rate", source_account_ref="A", old_scope=None, new_scope=s.payload())
    w, a, _, _ = scope(MagicMock(), p)
    assert all(
        x in w for x in ("store_id", "item_id", "msku", "business_date_la", "source_account_ref")
    )
    assert "any(:keys)" in ROLL
    for bad in (ImpactScope(store_ids=("S",)), ImpactScope(account_wide=True)):
        with pytest.raises(ValueError):
            scope(MagicMock(), dict(p, new_scope=bad.payload()))


def test_commission_window_and_booked_costs(monkeypatch):
    from decimal import Decimal

    from app.modules.base_data_linkage import scoped
    from app.modules.business_rules import manual_commission

    raw = ImpactScope(
        store_ids=("S",), date_from=date(2026, 1, 1), date_to_exclusive=date(2026, 2, 1)
    ).payload()
    band = dict(raw, rule_scope="price_range", price_min_amount="9", price_max_amount="10")
    p = dict(
        source_kind="commission",
        source_account_ref="a",
        old_scope=band,
        new_scope=dict(band, price_min_amount="12", price_max_amount=None),
    )
    db = MagicMock()
    apply = MagicMock()
    monkeypatch.setattr(manual_commission, "_apply", apply)
    monkeypatch.setattr(scoped, "period_rates", lambda *_: pytest.fail("unexpected WFS replay"))
    scoped.replay(db, p, date(2026, 1, 3))
    _, args, sql = apply.call_args.args
    assert sql.count("k.gross_sales_qty>0") == 2 and " OR " in sql
    assert sql.count("nullif(k.gross_sales_qty,0)>=") == 2
    assert sql.count("nullif(k.gross_sales_qty,0)<") == 1
    assert {Decimal(9), Decimal(10), Decimal(12)} <= set(args.values())
    for bad in (
        raw,
        dict(band, price_min_amount="10"),
        dict(band, price_min_amount="NaN"),
        dict(band, price_min_amount=None, price_max_amount=None),
    ):
        with pytest.raises(ValueError):
            scope(db, dict(p, new_scope=bad))


def test_conflicting_wfs_prices_across_chunks(monkeypatch):
    from app.modules.base_data_linkage import release_policy
    from app.modules.warehouse_wfs.operating_rates import save_batch

    monkeypatch.setattr(release_policy, "allow_wfs_period_write", lambda: True)
    db = MagicMock()
    r = dict(item="i", sku="m", sale_date="2026-01-01", value="6", standard="4")
    assert save_batch(db, "a", "s", [r] * 1000 + [dict(r, value="7")]) == 0
    assert all("INSERT INTO ops_wfs" not in str(c.args[0]) for c in db.execute.call_args_list)
