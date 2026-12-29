from unittest.mock import MagicMock

import pytest

from app.modules.woocommerce_config.service import WooCommerceConfigError
from app.modules.woocommerce_products.auto_publish_gateway import PublishGateway
from app.modules.woocommerce_products.auto_publish_policy import SITE_BRANDS, RemoteProduct
from app.modules.woocommerce_products.auto_publish_task import recheck_site_batch


def test_2000_items_per_site_use_40_batches_per_target_site():
    gateways = {host: MagicMock() for host in SITE_BRANDS}
    remote = {
        host: [
            RemoteProduct(1, "10000000001", "A", "publish"),
            RemoteProduct(2, "10000000002", "B", "publish"),
        ]
        for host in SITE_BRANDS
    }
    for gateway in gateways.values():
        gateway.lookup_batch.return_value = set()
    ids = [str(20000000000 + n) for n in range(2000)]
    for host, gateway in gateways.items():
        for offset in range(0, len(ids), 50):
            assert not recheck_site_batch(gateway, remote[host], ids[offset : offset + 50], {})
    assert sum(g.lookup_batch.call_count for g in gateways.values()) == 40 * len(SITE_BRANDS)
    assert not any(g.lookup.called for g in gateways.values())


def test_positive_controls_and_exact_membership_required():
    gateway = object.__new__(PublishGateway)
    gateway.pages = MagicMock(
        return_value=[
            {"id": 1, "sku": "10000000001"},
            {"id": 2, "sku": "10000000002"},
            {"id": 3, "sku": "20000000001"},
        ]
    )
    assert gateway.lookup_batch({"20000000001", "20000000002"}, {"10000000001", "10000000002"}) == {
        "20000000001"
    }
    gateway.pages.return_value = [{"id": 1, "sku": "10000000001"}]
    with pytest.raises(WooCommerceConfigError, match="WOO_BATCH_SKU_FILTER_UNVERIFIED"):
        gateway.lookup_batch({"20000000001"}, {"10000000001", "10000000002"})


def test_small_site_refresh_keeps_historical_identity_evidence():
    gateway = MagicMock()
    gateway.inventory.return_value = [RemoteProduct(1, "legacy", "A", "publish", ("20000000001",))]
    mapping = {1: {"20000000001"}}
    assert recheck_site_batch(gateway, [], ["20000000001"], mapping) == {"20000000001"}
    gateway.inventory.assert_called_once_with(mapping)
    gateway.lookup_batch.assert_not_called()


def test_empty_batch_fails_closed():
    with pytest.raises(WooCommerceConfigError, match="WOO_BATCH_SKU_QUERY_INVALID"):
        recheck_site_batch(MagicMock(), [], [], {})
