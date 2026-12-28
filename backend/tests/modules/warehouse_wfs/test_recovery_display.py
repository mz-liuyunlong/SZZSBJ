from decimal import Decimal as D

from app.modules.warehouse_wfs.service import _recovery_view


def test_recovery_view():
    row = dict(
        source_kind="future_lingxing_profit_order",
        currency_code="USD",
        affected_units=29,
        actual_unit_fee=D("6.22"),
        manual_unit_fee=D("3.45"),
        estimated_recover_amount=D("2.77"),
        theoretical_overcharge_amount=D("2.77"),
        recovered_amount=D("3"),
        estimate_formula="verified_order_sample_overcharge",
    )
    out = _recovery_view(row)
    assert out["estimated_recover_amount"] == D("80.33")
    assert out["pending_recover_amount"] == D("77.33")
    assert out["theoretical_overcharge_amount"] == row["estimated_recover_amount"] == D("2.77")
    assert _recovery_view(dict(row, recovered_amount=D("100")))["pending_recover_amount"] == 0
    assert _recovery_view(dict(row, actual_unit_fee=D("3")))["estimated_recover_amount"] == 0
    for diff in (
        dict(source_kind="manual"),
        dict(source_kind="legacy_mirror"),
        dict(affected_units=0),
        dict(manual_unit_fee=None),
        dict(currency_code="CAD"),
    ):
        assert _recovery_view(row | diff) == row | diff
