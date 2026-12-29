"""Real isolated PostgreSQL; the remote gateway is a deterministic test double."""

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AppEnvironment, get_settings, get_test_database_url
from app.modules.data_pages.models import WalmartListingDimension
from app.modules.integration_sync import execution
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncLock,
    IntegrationSyncRun,
)
from app.modules.woocommerce_config.models import WooCommerceStore
from app.modules.woocommerce_config.service import WooCommerceConfigError
from app.modules.woocommerce_products.auto_publish_gateway import CreateRejected, PublishGateway
from app.modules.woocommerce_products.auto_publish_policy import (
    SITE_BRANDS,
    Listing,
    PublishPolicy,
    make_plan,
    product_payload,
)
from app.modules.woocommerce_products.auto_publish_repository import (
    begin_submission,
    claim_recovery_attempt,
    get_claim,
    reserve,
    review,
    transition,
)
from app.modules.woocommerce_products.auto_publish_task import (
    _recover,
    submit_reserved,
)
from app.modules.woocommerce_products.models import (
    dim_woocommerce_products,
    map_woocommerce_listing,
)

pytestmark = pytest.mark.skipif(
    os.getenv("WOO_PUBLISH_PG_CI") != "1",
    reason="Dedicated isolated WooCommerce PostgreSQL CI only",
)


@pytest.fixture
def engine():
    cfg = get_settings()
    assert cfg.app_env is AppEnvironment.TEST
    url = get_test_database_url(cfg)
    assert url.database == "woo_publish_test_ci"
    assert url.host == "127.0.0.1" and url.port == 5432
    db = create_engine(url)
    try:
        with db.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == url.database
        yield db
    finally:
        db.dispose()


@pytest.fixture
def seeded(engine, monkeypatch):
    monkeypatch.setenv("WOO_EXCLUSIVE_PUBLISH_CHANNEL_CONFIRMED", "true")
    with Session(engine, expire_on_commit=False) as session:
        store = uuid4()
        item_id = str(uuid4().int)[:15]
        host = f"fixture-{store.hex}.example.com"
        session.add(
            WooCommerceStore(
                id=store,
                name="CI fixture",
                store_url=f"https://{host}",
                enabled=True,
                last_test_ok=True,
                consumer_key_ciphertext="fixture",
                consumer_secret_ciphertext="fixture",
                created_by="ci",
                updated_by="ci",
            )
        )
        session.add(
            WalmartListingDimension(
                id=uuid4(),
                source_account_ref="woo-ci",
                store_id="fixture-store",
                item_id=item_id,
                title="Test product",
                synced_at=datetime.now(UTC),
            )
        )
        session.commit()
        listing = Listing(
            item_id=item_id,
            account_ref="woo-ci",
            store_id="fixture-store",
            title="Test product",
            price=Decimal("10.00"),
            currency="USD",
            images=("https://i5.walmartimages.com/asr/fixture.jpeg",),
        )
        plan = make_plan([listing], {h: [] for h in SITE_BRANDS}, PublishPolicy())[0]
        # Exercise the real preflight and POST boundary without any network I/O.
        gateway = object.__new__(PublishGateway)
        gateway.addresses = ["127.0.0.1"]
        gateway.heartbeat = MagicMock()
        gateway.before_write = MagicMock()
        gateway._request = MagicMock()
        gateway.lookup = MagicMock()
        gateway.product = MagicMock()
        stores = {plan.site: (store, "fixture", "fixture")}
        gateways = {plan.site: gateway}
        yield session, plan, stores, gateways, gateway


def claim_new(session, plan, stores, policy=None):
    payload = product_payload(plan, 10, 20)
    assert reserve(session, plan, stores[plan.site][0], payload, uuid4(), 1, policy)
    session.commit()
    return payload


def remote_product(plan):
    return {
        "id": 101,
        "name": plan.listing.title,
        "sku": plan.item_id,
        "type": "simple",
        "status": "publish",
        "stock_status": "instock",
        "purchasable": True,
        "manage_stock": False,
        "price": "12.00",
        "regular_price": "12.00",
        "catalog_visibility": "visible",
        "brands": [{"id": 10, "name": "Fixture"}],
        "categories": [{"id": 20, "name": "Fixture"}],
        "images": [{"id": 1, "src": "https://example.com/image.jpg"}],
        "date_created_gmt": "2026-12-01T00:00:00",
        "date_modified_gmt": "2026-12-01T00:00:00",
    }


def configure_found(gateway, plan):
    gateway.lookup.return_value = [{"id": 101, "sku": plan.item_id}]
    gateway.product.return_value = remote_product(plan)


def test_rejected_can_retry_after_correction(seeded):
    session, plan, stores, gateways, gateway = seeded
    payload = claim_new(session, plan, stores)
    gateway._request.side_effect = CreateRejected("WOO_CREATE_INVALID_PARAM", 400)
    gateway.lookup.return_value = []
    assert submit_reserved(
        session,
        gateways,
        stores,
        gateway,
        plan.item_id,
        stores[plan.site][0],
        payload,
        "ci",
        lambda: None,
    ) == (False, "WOO_CREATE_INVALID_PARAM")
    assert get_claim(session, plan.item_id, stores[plan.site][0])["state"] == "REJECTED"
    corrected = replace(plan, listing=replace(plan.listing, title="Corrected"))
    payload = claim_new(session, corrected, stores)
    assert get_claim(session, plan.item_id, stores[plan.site][0])["attempt_count"] == 0
    gateway._request.side_effect = None
    configure_found(gateway, corrected)
    assert submit_reserved(
        session,
        gateways,
        stores,
        gateway,
        plan.item_id,
        stores[plan.site][0],
        payload,
        "ci",
        lambda: None,
    )[0]
    assert get_claim(session, plan.item_id, stores[plan.site][0])["state"] == "SUCCEEDED"
    assert gateway._request.call_count == 2


def test_timeout_remote_created_ingests_once(seeded):
    session, plan, stores, gateways, gateway = seeded
    payload = claim_new(session, plan, stores)
    gateway._request.side_effect = TimeoutError()
    configure_found(gateway, plan)
    assert submit_reserved(
        session,
        gateways,
        stores,
        gateway,
        plan.item_id,
        stores[plan.site][0],
        payload,
        "ci",
        lambda: None,
    )[0]
    assert get_claim(session, plan.item_id, stores[plan.site][0])["state"] == "SUCCEEDED"
    assert (
        session.scalar(
            select(dim_woocommerce_products.c.sku).where(
                dim_woocommerce_products.c.store_id == stores[plan.site][0],
            )
        )
        == plan.item_id
    )
    assert (
        session.scalar(
            select(map_woocommerce_listing.c.source_item_id).where(
                map_woocommerce_listing.c.woo_store_id == stores[plan.site][0],
            )
        )
        == plan.item_id
    )
    assert not reserve(session, plan, stores[plan.site][0], payload, uuid4(), 1)
    assert gateway._request.call_count == 1


def test_retry_limit_and_disabled(seeded):
    session, plan, stores, _, _ = seeded
    policy = PublishPolicy(retry_limit=1)
    payload = claim_new(session, plan, stores, policy)
    begin_submission(session, plan.item_id, stores[plan.site][0], payload)
    transition(session, plan.item_id, stores[plan.site][0], "REJECTED", "WOO_CREATE_INVALID_PARAM")
    session.commit()
    assert not reserve(
        session,
        plan,
        stores[plan.site][0],
        payload,
        uuid4(),
        1,
        PublishPolicy(retry_enabled=False),
    )
    claim_new(session, plan, stores, policy)
    begin_submission(session, plan.item_id, stores[plan.site][0], payload)
    transition(session, plan.item_id, stores[plan.site][0], "REJECTED", "WOO_CREATE_INVALID_PARAM")
    session.commit()
    assert not reserve(session, plan, stores[plan.site][0], payload, uuid4(), 1, policy)
    assert get_claim(session, plan.item_id, stores[plan.site][0])["attempt_count"] == 2


def test_crash_and_unknown_recovery_never_posts(seeded):
    session, plan, stores, gateways, gateway = seeded
    payload = claim_new(session, plan, stores)
    gateway.lookup.return_value = []
    begin_submission(session, plan.item_id, stores[plan.site][0], payload)
    session.commit()
    # A fresh worker sees the committed sending checkpoint left by a crashed worker.
    with Session(session.get_bind()) as resumed:
        saved = get_claim(resumed, plan.item_id, stores[plan.site][0])
        assert saved["state"] == "SUBMITTING"
        assert not _recover(resumed, gateways, stores, saved, "ci", lambda: None)
        assert get_claim(resumed, plan.item_id, stores[plan.site][0])["state"] == "UNKNOWN"
        assert not reserve(resumed, plan, stores[plan.site][0], payload, uuid4(), 1)
        assert claim_recovery_attempt(resumed, plan.item_id, stores[plan.site][0], 1)
        resumed.commit()
        assert not claim_recovery_attempt(resumed, plan.item_id, stores[plan.site][0], 1)
        configure_found(gateway, plan)
        assert _recover(
            resumed,
            gateways,
            stores,
            get_claim(resumed, plan.item_id, stores[plan.site][0]),
            "ci",
            lambda: None,
        )
        assert get_claim(resumed, plan.item_id, stores[plan.site][0])["state"] == "SUCCEEDED"
    gateway._request.assert_not_called()


def test_prepared_can_resume_but_sending_cannot(seeded):
    session, plan, stores, gateways, gateway = seeded
    payload = claim_new(session, plan, stores)
    store_id = stores[plan.site][0]
    for gate, code in (
        (gateway.heartbeat, "WOO_PUBLISH_BACKLOG_REMAINING"),
        (gateway.before_write, "WOO_STORE_NOT_VERIFIED"),
    ):
        gate.side_effect = WooCommerceConfigError(code)
        with pytest.raises(WooCommerceConfigError, match=code):
            submit_reserved(
                session,
                gateways,
                stores,
                gateway,
                plan.item_id,
                store_id,
                payload,
                "ci",
                lambda: None,
            )
        session.rollback()
        gate.side_effect = None
        gateway._request.assert_not_called()
        gateway.lookup.assert_not_called()
        saved = get_claim(session, plan.item_id, store_id)
        assert (saved["state"], saved["attempt_count"]) == ("PREPARED", 0)
        session.commit()
    with Session(session.get_bind()) as resumed:
        assert get_claim(resumed, plan.item_id, store_id)["state"] == "PREPARED"
        assert reserve(resumed, plan, store_id, payload, uuid4(), 1)
        begin_submission(resumed, plan.item_id, store_id, payload)
        resumed.commit()
        assert not reserve(resumed, plan, store_id, payload, uuid4(), 1)
        assert get_claim(resumed, plan.item_id, store_id)["state"] == "SUBMITTING"
    gateway._request.assert_not_called()


def test_same_item_can_claim_two_sites_without_reopening_original(seeded):
    session, plan, stores, _, _ = seeded
    first = stores[plan.site][0]
    payload = claim_new(session, plan, stores)
    begin_submission(session, plan.item_id, first, payload)
    second = uuid4()
    session.add(
        WooCommerceStore(
            id=second,
            name="CI second site",
            store_url=f"https://fixture-{second.hex}.example.com",
            enabled=True,
            last_test_ok=True,
            consumer_key_ciphertext="fixture",
            consumer_secret_ciphertext="fixture",
            created_by="ci",
            updated_by="ci",
        )
    )
    session.commit()
    other_plan = replace(plan, site="buhelor.com")
    other_payload = product_payload(other_plan, 30, 40)
    review(session, plan.item_id, second, "PRICE_MISSING", uuid4(), 1)
    assert reserve(session, other_plan, second, other_payload, uuid4(), 1)
    session.commit()
    assert get_claim(session, plan.item_id, first)["state"] == "SUBMITTING"
    assert get_claim(session, plan.item_id, second)["state"] == "PREPARED"
    assert not reserve(session, plan, first, payload, uuid4(), 1)


def test_gateway_heartbeat_can_lock_real_lease_before_post(seeded, monkeypatch):
    session, plan, stores, gateways, gateway = seeded
    engine = session.get_bind()
    store_id = stores[plan.site][0]
    payload = claim_new(session, plan, stores)
    now = datetime.now(UTC)
    interface_id, run_id = uuid4(), uuid4()
    key = f"woo-ci-{run_id.hex}"
    session.add(
        IntegrationInterface(
            id=interface_id,
            provider="woocommerce",
            interface_key=key,
            display_name="Isolated lease fixture",
            method="POST",
            endpoint_path=f"/fixture/{key}",
            request_kind="offset_page",
            handler_key="fixture",
            contract_version="v1",
        )
    )
    session.flush()
    session.add(
        IntegrationSyncRun(
            id=run_id,
            interface_id=interface_id,
            provider="woocommerce",
            interface_key=key,
            source_account_ref="fixture",
            trigger_type="manual",
            status="running",
            idempotency_key=key,
            started_at=now,
        )
    )
    session.flush()
    session.add(
        IntegrationSyncLock(
            provider="woocommerce",
            interface_key=key,
            run_id=run_id,
            lock_token_hash="a" * 64,
            acquired_at=now,
            heartbeat_at=now,
            expires_at=now + timedelta(minutes=5),
        )
    )
    session.commit()
    service = execution.SyncRunExecutionService(session)
    monkeypatch.setattr(execution, "get_session_factory", lambda: sessionmaker(bind=engine))
    successful_heartbeats = []

    def heartbeat():
        service._heartbeat_data_pages_lock(run_id, lock_timeout_ms=1000)
        successful_heartbeats.append(True)

    def create(method, path, address, body):
        assert method == "POST"
        heartbeat()
        with Session(engine) as independent:
            assert get_claim(independent, plan.item_id, store_id)["state"] == "SUBMITTING"

    gateway._request.side_effect = create
    configure_found(gateway, plan)
    assert submit_reserved(
        session,
        gateways,
        stores,
        gateway,
        plan.item_id,
        store_id,
        payload,
        "ci",
        lambda: service._guard_managed_commit(run_id),
    )[0]
    # The old implementation held this same lease row during create_once.
    assert successful_heartbeats == [True]
    assert get_claim(session, plan.item_id, store_id)["state"] == "SUCCEEDED"
