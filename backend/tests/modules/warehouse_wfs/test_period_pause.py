from decimal import Decimal as D
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.modules.base_data_linkage import release_policy as policy
from app.modules.base_data_linkage.plan import restore_collection
from app.modules.product_management.calculations import wfs_low_price_surcharge_usd
from app.modules.warehouse_wfs.operating_rates import protected_cost, save_batch


def test_wfs_pause(monkeypatch):
    db = Mock()
    monkeypatch.setattr(policy, "local_linkage_enabled", lambda: True)
    assert not policy.allow_wfs_period_write()

    with pytest.raises(RuntimeError, match="WFS_PERIOD_PAUSED"):
        save_batch(db, "a", "s", [{}])

    with pytest.raises(RuntimeError, match="WFS_PERIOD_PAUSED"):
        restore_collection(db, "a", uuid4())

    db.execute.assert_not_called()
    assert protected_cost(D("139.50"), D(2), D(0))[1] == D(279)


@pytest.mark.parametrize("price,fee", [("9.99", "4.45"), ("10", "3.45")])
def test_surcharge_once(price, fee):
    extra = wfs_low_price_surcharge_usd(D(price), standard_item=True)
    base = D(fee) - extra
    assert base == D("3.45")
    assert protected_cost(base, D(2), extra * 2)[1] == D(fee) * 2
