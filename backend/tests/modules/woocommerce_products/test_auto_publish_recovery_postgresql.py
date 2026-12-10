"""Real isolated PostgreSQL; the remote gateway is a deterministic test double."""

import os
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.core.config import AppEnvironment, get_settings, get_test_database_url
from app.modules.data_pages.models import WalmartListingDimension
from app.modules.woocommerce_config.models import WooCommerceStore
from app.modules.woocommerce_products.auto_publish_gateway import CreateRejected
from app.modules.woocommerce_products.auto_publish_policy import (
    Listing,
    PublishPolicy,
    make_plan,
    product_payload,
    SITE_BRANDS,
)
from app.modules.woocommerce_products.auto_publish_repository import (
    claim_recovery_attempt,
    get_claim,
    reserve,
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
        gateway = MagicMock()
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
    gateway.create_once.side_effect = CreateRejected("WOO_CREATE_INVALID_PARAM", 400)
    gateway.lookup.return_value = []
    assert submit_reserved(
        session, gateways, stores, gateway, plan.item_id, payload, "ci", lambda: None
    ) == (False, "WOO_CREATE_INVALID_PARAM")
    assert get_claim(session, plan.item_id)["state"] == "REJECTED"
    corrected = replace(plan, listing=replace(plan.listing, title="Corrected"))
    payload = claim_new(session, corrected, stores)
    assert get_claim(session, plan.item_id)["attempt_count"] == 1
    gateway.create_once.side_effect = None
    configure_found(gateway, corrected)
    assert submit_reserved(
        session, gateways, stores, gateway, plan.item_id, payload, "ci", lambda: None
    )[0]
    assert get_claim(session, plan.item_id)["state"] == "SUCCEEDED"
    assert gateway.create_once.call_count == 2


def test_timeout_remote_created_ingests_once(seeded):
    session, plan, stores, gateways, gateway = seeded
    payload = claim_new(session, plan, stores)
    gateway.create_once.side_effect = TimeoutError()
    configure_found(gateway, plan)
    assert submit_reserved(
        session, gateways, stores, gateway, plan.item_id, payload, "ci", lambda: None
    )[0]
    assert get_claim(session, plan.item_id)["state"] == "SUCCEEDED"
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
    assert gateway.create_once.call_count == 1


def test_retry_limit_and_disabled(seeded):
    session, plan, stores, _, _ = seeded
    policy = PublishPolicy(retry_limit=1)
    payload = claim_new(session, plan, stores, policy)
    transition(session, plan.item_id, "REJECTED", "WOO_CREATE_INVALID_PARAM")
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
    transition(session, plan.item_id, "REJECTED", "WOO_CREATE_INVALID_PARAM")
    session.commit()
    assert not reserve(session, plan, stores[plan.site][0], payload, uuid4(), 1, policy)
    assert get_claim(session, plan.item_id)["attempt_count"] == 2


def test_crash_and_unknown_recovery_never_posts(seeded):
    session, plan, stores, gateways, gateway = seeded
    payload = claim_new(session, plan, stores)
    gateway.lookup.return_value = []
    # A fresh worker sees the committed claim left by a crashed worker.
    with Session(session.get_bind()) as resumed:
        saved = get_claim(resumed, plan.item_id)
        assert saved["state"] == "SUBMITTING"
        assert not _recover(resumed, gateways, stores, saved, "ci", lambda: None)
        assert get_claim(resumed, plan.item_id)["state"] == "UNKNOWN"
        assert not reserve(resumed, plan, stores[plan.site][0], payload, uuid4(), 1)
        assert claim_recovery_attempt(resumed, plan.item_id, 1)
        resumed.commit()
        assert not claim_recovery_attempt(resumed, plan.item_id, 1)
        configure_found(gateway, plan)
        assert _recover(
            resumed, gateways, stores, get_claim(resumed, plan.item_id), "ci", lambda: None
        )
        assert get_claim(resumed, plan.item_id)["state"] == "SUCCEEDED"
    gateway.create_once.assert_not_called()
