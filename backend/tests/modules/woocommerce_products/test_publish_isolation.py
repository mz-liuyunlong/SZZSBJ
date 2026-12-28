"""Per-site failure tests with simulated WooCommerce endpoints."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from app.modules.woocommerce_config.service import WooCommerceConfigError
from app.modules.woocommerce_products import auto_publish_repository as repo
from app.modules.woocommerce_products import auto_publish_task as task
from app.modules.woocommerce_products.auto_publish_policy import (
    SITE_BRANDS,
    Listing,
    PublishPolicy,
    RemoteProduct,
    make_plan,
)

EXCLUDED = "lylhzrmdgc.com"
ITEM = "21600573921"
FIRST, SECOND, *REST = sorted(SITE_BRANDS)


def test_skip_before_decryption_and_dns(monkeypatch):
    assert len(SITE_BRANDS) == 7
    assert EXCLUDED not in SITE_BRANDS
    with pytest.raises(WooCommerceConfigError, match="WOO_PUBLISH_HOST_NOT_ALLOWED"):
        task.PublishGateway(EXCLUDED, "", "")
    with pytest.raises(ValueError, match="SCAN_INCOMPLETE"):
        make_plan([], {EXCLUDED: []}, PublishPolicy(), expected_sites=frozenset({EXCLUDED}))

    def row(host, **kwargs):
        return (
            dict(
                id=uuid4(),
                store_url="https://" + host,
                enabled=True,
                last_test_ok=True,
                consumer_key_ciphertext=host,
                consumer_secret_ciphertext=host,
            )
            | kwargs
        )

    session = MagicMock()
    session.execute.return_value.mappings.return_value = [
        row(EXCLUDED),
        row(FIRST, enabled=False),
        row(SECOND, last_test_ok=False),
        row(REST[0]),
        row(REST[1]),
        row(REST[2]),
        row(REST[2]),
    ]

    def decrypt(value):
        assert value not in (EXCLUDED, FIRST, SECOND)
        if value == REST[0]:
            raise WooCommerceConfigError("WOO_CREDENTIAL_UNAVAILABLE")
        return value

    monkeypatch.setattr(repo, "_decrypt", decrypt)
    errors = {}
    assert set(repo.load_stores(session, errors=errors)) == {REST[1]}
    assert errors == {
        SECOND: "WOO_STORE_NOT_VERIFIED",
        REST[0]: "WOO_CREDENTIAL_UNAVAILABLE",
        REST[2]: "WOO_DUPLICATE_STORE",
    }


@pytest.fixture
def job(monkeypatch):
    service = MagicMock()
    run = SimpleNamespace(
        id=uuid4(),
        config_id=uuid4(),
        trigger_type="schedule",
        status="running",
        work_items_total=0,
        work_items_succeeded=0,
        records_seen=0,
        records_written=0,
    )
    listing = Listing(
        ITEM,
        "primary",
        "1",
        "Product",
        Decimal("10.00"),
        "USD",
        ("https://i5.walmartimages.com/asr/test.jpeg",),
    )
    stores = {h: (uuid4(), "", "") for h in SITE_BRANDS}
    gateways = {h: MagicMock() for h in stores}
    for g in gateways.values():
        g.inventory.return_value = []
        g.lookup.return_value = []
        g.terms.return_value = (1, 2)
    monkeypatch.setenv("WOO_EXCLUSIVE_PUBLISH_CHANNEL_CONFIRMED", "true")

    def stub(name, result):
        monkeypatch.setattr(task, name, MagicMock(return_value=result))

    stub("load_policy", (1, PublishPolicy()))
    stub("load_sources", [listing])
    stub("assert_fresh_sources", None)
    stub("load_stores", stores)
    stub("assert_store_enabled", None)
    stub("load_mappings", {h: {} for h in stores})
    stub("get_claims", {(uuid4(), ITEM): {"state": "SUBMITTING"}})
    stub("reserve", True)
    stub("submit_reserved", (True, None))

    def gateway(host, *args, **kwargs):
        return gateways[host]

    monkeypatch.setattr(task, "PublishGateway", gateway)

    def execute():
        task._process(service, run, service.session, "test", MagicMock(), MagicMock())

    return service, run, gateways, execute


@pytest.mark.parametrize("stage", ["inventory", "lookup", "terms"])
def test_broken_site_does_not_block_later_creates(job, stage):
    service, run, gateways, execute = job
    getattr(gateways[FIRST], stage).side_effect = WooCommerceConfigError("WOO_RESPONSE_INVALID")
    gateways[SECOND].inventory.return_value = [RemoteProduct(1, ITEM, "Product", "publish")]
    execute()
    assert [c.args[1].site for c in task.reserve.call_args_list] == REST
    assert run.records_written == 5
    assert [c.args[0].ordinal for c in service.session.add.call_args_list] == list(range(1, 6))
    service._fail.assert_called_once_with(run, "WOO_PUBLISH_PARTIAL")
    assert any(
        c.args[-1] == {"site": FIRST, "error_code": "WOO_RESPONSE_INVALID"}
        for c in service._event.call_args_list
    )


def test_excluded_history_does_not_block_seven_stores(job):
    service, run, _, execute = job
    execute()
    assert run.records_written == 7
    assert run.status == "succeeded"
    service._fail.assert_not_called()


@pytest.mark.parametrize(
    "error", [task.PublishLeaseError("WOO_CONNECTION_FAILED"), SoftTimeLimitExceeded()]
)
def test_lease_loss_and_worker_timeout_still_stop_all_sites(job, error):
    _, _, gateways, execute = job
    gateways[FIRST].inventory.side_effect = error
    with pytest.raises(type(error)):
        execute()
    gateways[SECOND].inventory.assert_not_called()
    task.reserve.assert_not_called()


def test_malformed_catalog_skips_only_its_site(job):
    service, run, gateways, execute = job
    gateways[FIRST].inventory.side_effect = TypeError("private response data")
    execute()
    assert run.records_written == 6
    assert "private response data" not in str(service._event.call_args_list)
    gateways[FIRST].terms.assert_not_called()


def test_slow_site_cannot_take_the_whole_budget(job, monkeypatch):
    _, run, _, execute = job
    # The first site's scan uses its share; subsequent sites have time left.
    clock = iter([0, 0])
    monkeypatch.setattr(task, "monotonic", lambda: next(clock, task.PUBLISH_BUDGET_SECONDS / 6))
    execute()
    assert run.records_written == 6
    assert all(c.args[1].site != FIRST for c in task.reserve.call_args_list)


def test_disabled_task_stops_before_any_site(job):
    _, _, gateways, execute = job
    task.load_policy.return_value = (1, PublishPolicy(enabled=False))
    execute()
    task.load_stores.assert_not_called()
    assert not any(g.inventory.called for g in gateways.values())
