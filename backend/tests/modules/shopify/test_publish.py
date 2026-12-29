import os
from dataclasses import replace
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import get_settings, get_test_database_url
from app.modules.integration_sync.models import IntegrationSyncConfig, IntegrationSyncRun
from app.modules.shopify import client, contracts, router, worker
from app.modules.shopify import operations as op
from app.modules.shopify.publish import candidates, identity, images, publish
from app.modules.shopify.schema_0161 import claims, stores
from app.modules.woocommerce_products import auto_publish_policy as policy

row = policy.Listing(
    "123456",
    "primary",
    "shop",
    "Test",
    Decimal("19.99"),
    "USD",
    ("https://i.walmartimages.com/abc",),
    local_sku="YC001",
    msku="YC001-1A",
)
plan, sku, watch, _ = next(candidates([row], {}))


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "abc.myshopify.com.evil.com",
        "a/b.myshopify.com",
        "http://a.myshopify.com",
        "user@a.myshopify.com",
    ],
)
def test_invalid_origin(host):
    with pytest.raises(ValidationError):
        router.Input(host=host, version=0)


def test_price_conflict_stock_and_exclusions():
    assert plan.retail == Decimal("21.99")
    other = replace(row, item_id="234567")
    choices = list(
        candidates(
            [row, replace(row, price=Decimal("12")), other], {("primary", "shop", "234567"): 1}
        )
    )
    assert choices[0][0].item_id == other.item_id
    assert choices[1][0].status == "PRICE_CONFLICT"
    for value in ("QH888", "XY2007", None):
        assert not list(candidates([replace(row, local_sku=value)], {}))


def test_history():
    p = dict(
        handle="lyl-123456", title=" TEST ", tags=["wm-123456"], variants=[dict(sku="YC001-1U")]
    )
    assert {"123456", "yc001", "title:test"} <= identity(p) & watch
    assert not policy.bindable("lylhzrmdgc.com")
    assert not policy.bindable("example.myshopify.com")
    assert not any(map(policy.bindable, policy.SITE_BRANDS))
    host = "woo.example.com"
    token = policy.extra_site.set(host)
    try:
        assert policy.authorized_sites()[host] == "LYLHZRMDGC"
        assert (
            policy.make_plan(
                [row], {host: []}, policy.PublishPolicy(), expected_sites=frozenset([host])
            )[0].status
            == "READY"
        )
    finally:
        policy.extra_site.reset(token)
    assert host not in policy.authorized_sites()


def test_token_expiration_and_partial_scan(monkeypatch):
    monkeypatch.setattr(client, "_decrypt", str)
    c = client.Client(
        dict(
            host="test.myshopify.com", publication=None, client_cipher="test", secret_cipher="test"
        )
    )
    c.post = Mock(
        side_effect=[
            {"access_token": "one", "expires_in": 3600},
            {"data": {"ok": 1}},
            {"data": {"ok": 1}},
            {"access_token": "two", "expires_in": 3600},
            {"data": {"ok": 1}},
        ]
    )
    c.api("query")
    c.api("query")
    assert c.post.call_count == 3
    c.expires = 0
    c.api("query")
    assert c.token == "two"
    c.counts = Mock(return_value=(1, 1))
    c.products = Mock(return_value=[])
    with pytest.raises(client.Fault, match="SCAN_INCOMPLETE"):
        c.scan()


class Shop:
    pub = "online"

    def __init__(self):
        self.actions = []
        self.p = None

    def products(self, q):
        return [self.p] if self.p else []

    def api(self, query, **kw):
        if query == op.GET:
            return {"product": self.p}
        assert query == op.DUP
        empty = dict(nodes=[], pageInfo=dict(hasNextPage=False))
        return dict(productByIdentifier=None, products=empty, productVariants=empty)

    def mutate(self, query, **kw):
        self.actions.append(query)
        if query == op.CREATE:
            self.p = dict(
                **kw["p"],
                id="gid",
                publishedOnPublication=False,
                variants=dict(nodes=[dict(id="vid", sku="", price="0")]),
                media=dict(nodes=[], pageInfo=dict(hasNextPage=False)),
            )
            return {"product": self.p}
        if query == op.PRICE:
            self.p["variants"]["nodes"][0].update(sku=sku, price=kw["v"][0]["price"])
        elif query == op.MEDIA:
            self.p["media"]["nodes"] = [dict(status="READY", image={"url": "ok"})]
        elif query == op.ACTIVE:
            self.p["status"] = "ACTIVE"
        elif query == op.PUBLISH:
            assert kw["pub"] == "online"
            self.p["publishedOnPublication"] = True


def test_only_owned_draft_and_no_replay(monkeypatch):
    monkeypatch.setattr("app.modules.shopify.publish.time.sleep", lambda _: None)
    c = Shop()
    save = Mock()
    publish(c, plan, sku, watch, None, save)
    assert c.actions == [op.CREATE, op.PRICE, op.MEDIA, op.ACTIVE, op.PUBLISH]
    prior = dict(gid=None, price=plan.retail, sku=sku, marker=c.p["tags"][0])
    c.actions.clear()
    publish(c, plan, sku, watch, prior, save)
    assert c.actions == []
    c.p["status"] = "DRAFT"
    c.p["publishedOnPublication"] = False
    publish(c, plan, sku, watch, prior, save)
    assert c.actions == [op.ACTIVE, op.PUBLISH]
    c.p = None
    with pytest.raises(client.Fault, match="UNKNOWN_CREATE"):
        publish(c, plan, sku, watch, prior, save)
    assert op.CREATE not in c.actions


def test_repair_only_on_rejection(monkeypatch):
    monkeypatch.setattr("app.modules.shopify.publish.time.sleep", lambda _: None)
    repair = Mock(return_value=[["valid"]])
    monkeypatch.setattr("app.modules.shopify.publish.repair_candidates", repair)
    c = Mock()
    c.mutate.side_effect = [client.Rejected("bad"), None]
    images(
        c,
        lambda: dict(media=dict(nodes=[dict(status="READY", image=True)])),
        dict(id="a", media=dict(nodes=[])),
        ["bad"],
    )
    repair.assert_called_once()
    assert c.mutate.call_count == 2


@pytest.mark.skipif(os.getenv("WOO_PUBLISH_PG_CI") != "1", reason="isolated PostgreSQL only")
def test_real_task_registration_store_lock_and_replay(monkeypatch):
    url = get_test_database_url(get_settings())
    assert (url.host, url.database, url.port) == ("127.0.0.1", "woo_publish_test_ci", 5432)
    engine = sa.create_engine(url)
    sid = uuid4()
    with engine.connect() as conn, conn.begin() as tx, Session(conn, expire_on_commit=False) as s:
        s.execute(
            stores.insert().values(
                id=sid,
                brand=policy.BRAND,
                host="a.myshopify.com",
                version=1,
                client_cipher="x",
                secret_cipher="x",
                updated_by="t",
            )
        )
        contracts.register(s, sid, True)
        ref = contracts.PREFIX + str(sid)
        configs = list(
            s.scalars(sa.select(IntegrationSyncConfig).filter_by(source_account_ref=ref))
        )
        assert sorted(c.is_enabled for c in configs) == [False, True]
        assert not any(c.schedule_enabled for c in configs)
        stmt = sa.text("select pg_try_advisory_xact_lock(hashtextextended(:key,0))")
        assert s.scalar(stmt, {"key": ref})
        with engine.connect() as rival:
            assert not rival.scalar(stmt, {"key": ref})
            from app.modules.woocommerce_products.auto_publish_task import LOCK

            assert rival.scalar(stmt, {"key": LOCK})
        worker.reconcile(s, sid, [])
        monkeypatch.setattr(
            worker,
            "load_sources",
            lambda s: [
                row,
                replace(row, item_id="999998", title="B", local_sku="B", msku="B"),
                replace(row, item_id="999999", title="C", local_sku="C", msku="C"),
            ],
        )
        monkeypatch.setattr(worker, "assert_fresh_sources", lambda *_: None)

        def send(c, p, sku, watch, old, save):
            if old:
                raise client.Fault("UNKNOWN_CREATE")
            save("SUBMITTING", uuid4().hex)
            if sku == "B":
                raise TimeoutError()
            save("VERIFIED", uuid4().hex, "p")

        monkeypatch.setattr(worker, "publish", send)
        products = [
            dict(
                id="old",
                handle="legacy",
                title="Test",
                tags=[],
                variants=[],
                status="ACTIVE",
                publishedOnPublication=True,
            )
        ]

        def new_run():
            return IntegrationSyncRun(id=uuid4())

        preview = worker.process(s, new_run(), sid, None, products, lambda: None, preview=True)
        assert preview == {"protected": 1, "READY": 2}
        assert s.scalar(sa.select(sa.func.count()).select_from(claims).filter_by(store_id=sid)) == 0
        result = worker.process(s, new_run(), sid, None, products, lambda: None)
        assert result["review"] == result["protected"] == result["verified"] == 1
        result = worker.process(s, new_run(), sid, None, products, lambda: None)
        assert result["UNKNOWN_CREATE"] == 1 and result["protected"] == 2
        # Both platforms may independently publish the same item. A Shopify
        # record has no authority over the absence of that product on Woo.
        host = "aqdmz.com"
        assert (
            policy.make_plan(
                [row], {host: []}, policy.PublishPolicy(), expected_sites=frozenset({host})
            )[0].status
            == "READY"
        )
        worker.reconcile(s, sid, products)
        worker.reconcile(s, sid, [])
        dry = worker.process(s, new_run(), sid, None, [], lambda: None, preview=True)
        assert dry["protected"] == 2
        assert s.scalar(sa.select(sa.func.count()).select_from(claims).filter_by(store_id=sid)) == 2
        tx.rollback()
    engine.dispose()


def test_all_routes_require_admin():
    from app.core.permissions import require_super_admin

    for route in router.router.routes:
        assert any(d.call is require_super_admin for d in route.dependant.dependencies)


@pytest.mark.skipif(os.getenv("WOO_PUBLISH_PG_CI") != "1", reason="isolated PostgreSQL only")
def test_store_api_and_read_only_fence(monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy.orm import sessionmaker
    from starlette.requests import Request

    from app.core.api import ApiError
    from app.core.auth import Principal
    from app.modules.woocommerce_config.models import WooCommerceStore
    from app.modules.woocommerce_products import auto_publish_repository as repo

    url = get_test_database_url(get_settings())
    assert (url.host, url.database, url.port) == ("127.0.0.1", "woo_publish_test_ci", 5432)
    engine = sa.create_engine(url)
    with engine.connect() as conn, conn.begin() as tx:
        factory = sessionmaker(
            conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        monkeypatch.setattr(router, "allowed_write_target", lambda: None)
        monkeypatch.setattr(router, "get_session_factory", lambda: factory)
        monkeypatch.setattr(router, "_encrypt", lambda _: "encrypted")
        request = Request({"type": "http", "headers": []})
        actor = Principal("1", frozenset({"*"}), True)
        cfg = dict(
            host="test.myshopify.com", version=0, client_id="private", client_secret="private"
        )
        shop = router.create(request, router.Input(**cfg), actor).data
        assert not shop.enabled and "private" not in shop.model_dump_json()

        def enable(version):
            return router.edit(
                request, shop.id, router.Input(host=shop.host, version=version, enabled=True), actor
            )

        with pytest.raises(ApiError, match=".*"):
            enable(1)
        info = dict(domain="example.com", publication="online", shop_gid="shop")
        monkeypatch.setattr(client.Client, "verify", lambda self: info)
        assert router.probe(request, shop.id, actor).data.last_test_code == "OK"
        with pytest.raises(ApiError):
            enable(1)
        assert enable(2).data.enabled
        with factory() as s:
            ref = contracts.PREFIX + str(shop.id)
            task = s.scalar(
                sa.select(IntegrationSyncConfig).filter_by(source_account_ref=ref, is_enabled=False)
            )
            run = SimpleNamespace(id=uuid4(), config_id=task.id, interface_key=contracts.PUBLISH)
            service = Mock(session=s)
            with pytest.raises(client.Fault, match="FIRST_SYNC_REQUIRED"):
                worker.perform(service, run, task.interface_id, shop.id)
            sync = s.scalar(
                sa.select(IntegrationSyncConfig).filter_by(source_account_ref=ref, is_enabled=True)
            )
            run.config_id = sync.id
            run.interface_key = contracts.SYNC
            monkeypatch.setattr(
                client.Client,
                "scan",
                lambda self: [
                    dict(
                        id="a",
                        handle="abc",
                        title="Test",
                        tags=[],
                        variants=[],
                        status="ACTIVE",
                        publishedOnPublication=True,
                    )
                ],
            )
            monkeypatch.setattr(
                client.Client, "mutate", lambda *a, **kw: pytest.fail("unexpected write")
            )
            worker.perform(service, run, sync.interface_id, shop.id)
            assert run.status == "succeeded"
            mode = router.read(request, actor).data
            assert not any(mode.schedules.values()) and mode.count == 1
            woo_id = uuid4()
            woo_url = "https://woo.example.com"
            s.add(
                WooCommerceStore(
                    id=woo_id,
                    name="brand",
                    store_url=woo_url,
                    enabled=True,
                    last_test_ok=True,
                    consumer_key_ciphertext="x",
                    consumer_secret_ciphertext="x",
                    created_by="1",
                    updated_by="1",
                )
            )
            s.commit()
            router.bind(
                request, router.Binding(previous=None, store_id=woo_id, store_url=woo_url), actor
            )
            assert router.read(request, actor).data.woo_id == woo_id
            monkeypatch.setattr(repo, "_decrypt", str)
            assert repo.load_stores(s)["woo.example.com"][0] == woo_id
            router.edit(
                request, shop.id, router.Input(host=shop.host, version=3, enabled=False), actor
            )
            assert repo.load_stores(s)["woo.example.com"][0] == woo_id
            assert not router.read(request, actor).data.shops[0].enabled
            enable(4)
            router.bind(
                request, router.Binding(previous=woo_id, store_id=None, store_url=None), actor
            )
            assert "woo.example.com" not in repo.load_stores(s)
            assert router.read(request, actor).data.shops[0].enabled
        tx.rollback()
    engine.dispose()
