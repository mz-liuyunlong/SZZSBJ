from copy import copy
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.modules.base_data_linkage.product_current import profile_changed, profile_values
from app.modules.sku_detail.calculations import SnapshotValues


def evidence(amount=Decimal("27.09"), currency="CNY", box=20):
    identity = SimpleNamespace(
        id=uuid4(), provider="lingxing", source_account_ref="a", lingxing_sku_id="synthetic-1"
    )
    base = {key: None for key in SnapshotValues.__annotations__}
    base.update(
        us_first_leg_cost=amount,
        us_first_leg_currency=currency,
        box_pcs=box,
        purchase_cost_cny=Decimal("9.50"),
        purchase_cost_currency_code="CNY",
    )
    snapshot = SimpleNamespace(
        **base,
        id=uuid4(),
        identity_id=identity.id,
        provider=identity.provider,
        source_account_ref="a",
        lingxing_sku_id=identity.lingxing_sku_id,
        source_run_id=uuid4(),
        business_hash="a" * 64,
        source_observed_at=datetime.now(UTC),
    )
    current = copy(snapshot)
    current.source_snapshot_id = snapshot.id
    current.id = uuid4()
    return identity, current, snapshot


@pytest.mark.parametrize(
    "amount,currency,box",
    [
        (Decimal("27.09"), "CNY", 20),
        (Decimal("0"), "CNY", None),
        (Decimal("10.5"), "USD", 0),
        (None, None, 8),
    ],
)
def test_profile_uses_source_not_box_count(amount, currency, box):
    identity, current, snapshot = evidence(amount, currency, box)
    result = profile_values(identity, current, snapshot)
    assert result["unit_first_leg_cost"] == amount
    assert result["unit_first_leg_currency"] == currency
    assert result["purchase_cost_cny"] == Decimal("9.50")
    assert result["source_snapshot_id"] == snapshot.id
    assert result["source_run_id"] == snapshot.source_run_id
    assert result["calc_version"] == "v2"


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_account_ref", "b"),
        ("identity_id", uuid4()),
        ("source_snapshot_id", uuid4()),
        ("source_run_id", uuid4()),
        ("us_first_leg_cost", Decimal("1")),
    ],
)
def test_wrong_source_is_blocked(field, value):
    identity, current, snapshot = evidence()
    setattr(current, field, value)
    with pytest.raises(ValueError, match="SOURCE_INCOMPLETE"):
        profile_values(identity, current, snapshot)


def test_no_snapshot_is_blocked():
    identity, current, _ = evidence()
    with pytest.raises(ValueError, match="SOURCE_INCOMPLETE"):
        profile_values(identity, current, None)


def test_unchanged_profile_is_not_rewritten():
    identity, current, snapshot = evidence()
    values = profile_values(identity, current, snapshot)
    profile = SimpleNamespace(**values)
    assert not profile_changed(profile, values)
    profile.calc_version = "v1"
    assert profile_changed(profile, values)
    assert profile_changed(None, values)


def test_legacy_divided_first_leg_is_rebuilt():
    identity, current, snapshot = evidence()
    values = profile_values(identity, current, snapshot)
    profile = SimpleNamespace(**values)
    profile.unit_first_leg_cost = Decimal("1.3545")
    assert profile_changed(profile, values)
