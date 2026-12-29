"""Persist task-center counts with catalog and publish transactions."""

import os
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.config import get_settings, get_test_database_url
from app.modules.integration_sync.execution import SyncRunExecutionService
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
)
from app.modules.shopify import contracts, worker
from app.modules.shopify.schema_0161 import stores
from app.modules.woocommerce_products.auto_publish_policy import BRAND, Listing

pytestmark = pytest.mark.skipif(
    os.getenv("WOO_PUBLISH_PG_CI") != "1", reason="isolated PostgreSQL only"
)


@pytest.fixture
def task(monkeypatch):
    url = get_test_database_url(get_settings())
    assert (url.host, url.database, url.port) == ("127.0.0.1", "woo_publish_test_ci", 5432)
    engine = sa.create_engine(url)
    sid = uuid4()
    ref = contracts.PREFIX + str(sid)
    client = Mock()
    client.verify.return_value = {"publication": "online"}
    client.scan.return_value = [
        dict(
            id="old",
            handle="old",
            title="old",
            tags=[],
            variants=[{"sku": "A"}, {"sku": "B"}],
            status="ACTIVE",
            publishedOnPublication=True,
        )
    ]
    monkeypatch.setattr(worker, "Client", lambda *args: client)
    monkeypatch.setattr(worker, "assert_fresh_sources", lambda *_: None)
    monkeypatch.setattr(
        worker,
        "load_sources",
        lambda _: [
            Listing(
                str(100000 + i),
                "primary",
                "shop",
                name,
                Decimal("10"),
                "USD",
                ("https://i.walmartimages.com/x",),
                local_sku=name,
                msku=name,
            )
            for i, name in enumerate("ACD")
        ],
    )
    with (
        engine.connect() as conn,
        conn.begin() as tx,
        Session(conn, join_transaction_mode="create_savepoint") as s,
    ):
        s.execute(
            stores.insert().values(
                id=sid,
                brand=BRAND,
                host="a.myshopify.com",
                version=1,
                client_cipher="x",
                secret_cipher="x",
                updated_by="t",
                enabled=True,
                last_test_code="OK",
                publication="online",
            )
        )
        contracts.register(s, sid, True)
        service = SyncRunExecutionService(s)
        monkeypatch.setattr(service, "_guard_managed_commit", lambda _: None)

        def start(key):
            cfg = s.scalar(
                sa.select(IntegrationSyncConfig)
                .join(
                    IntegrationInterface,
                    IntegrationInterface.id == IntegrationSyncConfig.interface_id,
                )
                .where(
                    IntegrationSyncConfig.source_account_ref == ref,
                    IntegrationInterface.interface_key == key,
                )
            )
            cfg.is_enabled = True
            run = IntegrationSyncRun(
                config_id=cfg.id,
                interface_id=cfg.interface_id,
                provider="shopify",
                interface_key=key,
                source_account_ref=ref,
                trigger_type="manual",
                status="running",
                idempotency_key=uuid4().hex,
            )
            s.add(run)
            s.commit()
            try:
                worker.perform(service, run, cfg.interface_id, sid)
            except worker.Stop:
                s.rollback()
                raise
            s.refresh(run)
            return run.records_seen, run.records_written

        yield start, s, client
        tx.rollback()
    engine.dispose()


def test_sync_counts_products_not_variants_or_preview_candidates(task):
    start, _, client = task
    assert start(contracts.SYNC) == (1, 1)
    assert start(contracts.SYNC) == (1, 1)
    client.scan.return_value = []
    assert start(contracts.SYNC) == (0, 0)
    client.mutate.assert_not_called()


def test_publish_counts_only_verified_and_retains_progress_on_stop(task, monkeypatch):
    start, s, _ = task
    assert start(contracts.SYNC) == (1, 1)

    def send(client, plan, sku, watch, old, save):
        save("SUBMITTING", uuid4().hex)
        if sku == "D":
            raise worker.Stop("SHOPIFY_DISABLED")
        save("DRAFT", "marker", "product")
        save("VERIFIED", "marker", "product")

    monkeypatch.setattr(worker, "publish", send)
    with pytest.raises(worker.Stop):
        start(contracts.PUBLISH)
    run = s.scalar(
        sa.select(IntegrationSyncRun).filter_by(interface_key=contracts.PUBLISH, status="running")
    )
    assert (run.records_seen, run.records_written) == (3, 1)


def test_publish_skip_review_and_success(task, monkeypatch):
    start, _, _ = task
    assert start(contracts.SYNC) == (1, 1)

    def send(client, plan, sku, watch, old, save):
        if sku == "C":
            raise TimeoutError()
        save("VERIFIED", "marker", "product")

    monkeypatch.setattr(worker, "publish", send)
    assert start(contracts.PUBLISH) == (3, 1)
    # Replaying skips the verified item. Only the timed-out item needs review.
    assert start(contracts.PUBLISH) == (3, 0)
