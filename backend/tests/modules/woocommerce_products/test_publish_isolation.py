"""Per-site failure tests with simulated WooCommerce endpoints."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import OperationalError

from app.modules.woocommerce_config.service import WooCommerceConfigError
from app.modules.woocommerce_products import auto_publish_repository as repo
from app.modules.woocommerce_products import auto_publish_task as task
from app.modules.woocommerce_products.auto_publish_gateway import PublishGateway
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


def db_failure(state, disconnected=False):
    cause = RuntimeError("database detail")
    cause.sqlstate = state
    return OperationalError(None, None, cause, connection_invalidated=disconnected)


@pytest.mark.parametrize(
    "fault", [RuntimeError("transport"), db_failure("55P03"), db_failure("40P01")]
)
def test_first_site_failure_is_rolled_back_and_other_six_publish(job, fault):
    service, run, gateways, execute = job
    if isinstance(fault, OperationalError):
        task.reserve.side_effect = [fault] + [True] * 6
    else:
        gateways[FIRST].inventory.side_effect = fault
    execute()
    assert run.records_written == 6
    service.session.rollback.assert_called()
    service._fail.assert_called_once_with(run, "WOO_PUBLISH_PARTIAL")
    assert [c.args[3] for c in task.submit_reserved.call_args_list] == [
        gateways[h] for h in sorted(SITE_BRANDS) if h != FIRST
    ]


@pytest.mark.parametrize(
    "fault",
    [
        db_failure("08006", True),
        db_failure("42P01"),
        WooCommerceConfigError("WOO_PUBLISH_RULE_CHANGED"),
        RuntimeError("SYNC_LOCK_LEASE_LOST"),
    ],
)
def test_global_failures_stop_all_sites(job, fault):
    _, _, gateways, execute = job
    gateways[FIRST].inventory.side_effect = fault
    with pytest.raises(type(fault)):
        execute()
    gateways[SECOND].inventory.assert_not_called()


def test_disable_during_scan_prevents_terms_and_create(job):
    _, run, gateways, execute = job
    task.assert_store_enabled.side_effect = [
        None,
        WooCommerceConfigError("WOO_STORE_NOT_VERIFIED"),
    ] + [None] * 40
    execute()
    gateways[FIRST].terms.assert_not_called()
    assert run.records_written == 6
    assert all(c.args[1].site != FIRST for c in task.reserve.call_args_list)


@pytest.mark.parametrize("kind", ["brands", "categories"])
def test_disabled_after_term_lookup_never_posts(kind):
    g = object.__new__(PublishGateway)
    g.addresses = ["127.0.0.1"]
    g.host = FIRST
    g.pages = MagicMock(return_value=[])
    g.heartbeat = MagicMock()
    g._request = MagicMock()
    g.before_write = MagicMock(side_effect=WooCommerceConfigError("WOO_STORE_NOT_VERIFIED"))
    with pytest.raises(WooCommerceConfigError, match="WOO_STORE_NOT_VERIFIED"):
        g._term(kind)
    g._request.assert_not_called()
    g.pages.assert_called_once()


@pytest.mark.parametrize("fault", [RuntimeError("item failure"), db_failure("55P03")])
def test_single_item_does_not_block_next_item_on_same_site(job, fault):
    from dataclasses import replace

    service, run, _, execute = job
    other = "21600573922"
    rows = task.load_sources.return_value
    rows.append(replace(rows[0], item_id=other))
    task.reserve.side_effect = [fault] + [True] * 13
    execute()
    assert run.records_written == 13
    assert task.submit_reserved.call_args_list[0].args[4] == other
    assert task.submit_reserved.call_args_list[0].args[3] == job[2][FIRST]
    assert any(
        c.args[3] == "WOO_PUBLISH_ITEM_FAILED" and c.args[4]["item_id"] == ITEM
        for c in service._event.call_args_list
    )


@pytest.mark.parametrize("broken", [False, True])
def test_image_repair_waits_for_normal_products_and_does_not_block_other_sites(
    job, monkeypatch, broken
):
    from dataclasses import replace

    service, run, gateways, execute = job
    run.work_items_failed = 0
    other = "21600573922"
    rows = task.load_sources.return_value
    rows.append(replace(rows[0], item_id=other))
    events = []

    def send(*args, **kwargs):
        host = next(h for h, g in gateways.items() if g is args[3])
        events.append((host, args[4]))
        if host == FIRST and args[4] == ITEM and not kwargs.get("retry_images"):
            return False, "WOO_CREATE_INVALID_IMAGE_ID"
        return True, None

    def repair(*args):
        events.append("repair")
        if broken:
            raise RuntimeError("unreadable image")
        return [[rows[0].images[0]]]

    task.submit_reserved.side_effect = send
    monkeypatch.setattr(task, "repair_candidates", repair)
    monkeypatch.setattr(task, "get_claim", lambda *args: {"state": "REJECTED", "attempt_count": 1})
    monkeypatch.setattr(task, "prepare_image_retry", lambda *args: True)
    execute()
    assert events[:3] == [(FIRST, ITEM), (FIRST, other), "repair"]
    assert events.count("repair") == 1
    assert (SECOND, ITEM) in events
    assert run.records_written == (13 if broken else 14)
    if broken:
        service._fail.assert_called_once()
    else:
        service._fail.assert_not_called()
