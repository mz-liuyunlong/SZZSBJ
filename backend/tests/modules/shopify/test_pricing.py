import os
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.config import get_settings, get_test_database_url
from app.modules.data_pages.models import ListingManagementCurrentMart, WalmartListingDimension
from app.modules.shopify import pricing, router, worker
from app.modules.shopify.schema_0161 import stores
from app.modules.woocommerce_products.price_edit import PriceEditRequest


def test_woo_grant_does_not_grant_shopify(monkeypatch):
    repo = Mock()
    monkeypatch.setattr(pricing, "RbacRepository", lambda _: repo)
    repo.resolve_business_scope.return_value = {"woo:123"}
    actor = Principal("12", frozenset({pricing.PRICE_EDIT_PERMISSION}), False)
    assert pricing.scope(None, actor) == set()
    repo.resolve_business_scope.return_value = {"shopify:456"}
    assert pricing.scope(None, actor) == {"456"}


@pytest.mark.skipif(os.getenv("WOO_PUBLISH_PG_CI") != "1", reason="isolated PostgreSQL only")
def test_variant_price_only(monkeypatch):
    url = get_test_database_url(get_settings())
    assert (url.host, url.database, url.port) == ("127.0.0.1", "woo_publish_test_ci", 5432)
    engine = sa.create_engine(url)
    sid = uuid4()
    actor = Principal("1", frozenset({"*"}), True)
    req = Request({"type": "http", "headers": []})
    with engine.connect() as conn, conn.begin() as tx:
        factory = sessionmaker(conn, join_transaction_mode="create_savepoint")
        for module in (router, pricing):
            monkeypatch.setattr(module, "get_session_factory", lambda: factory)
        monkeypatch.setattr(router, "allowed_write_target", lambda: None)
        identity = dict(domain="example.com", shop_gid="shop", publication="online")
        gid = "gid://shopify/Product/123"
        vid = "gid://shopify/ProductVariant/98765432101234567"
        v = dict(
            id=vid, sku="a", price="25.00", inventoryItem={"tracked": True}, inventoryQuantity=12
        )
        product = dict(
            id=gid,
            title="Pan",
            handle="pan",
            status="ACTIVE",
            publishedOnPublication=True,
            vendor="Vendor",
            descriptionHtml="<p>" + ("abc" * 1000) + "</p>",
            media=dict(
                nodes=[dict(status="READY", image={"url": "https://cdn.shopify.com/1"})],
                pageInfo={"hasNextPage": False},
            ),
        )
        with factory.begin() as s:
            s.execute(
                stores.insert().values(
                    id=sid,
                    brand="LYLHZRMDGC",
                    host="demo.myshopify.com",
                    version=1,
                    enabled=True,
                    last_test_code="OK",
                    client_cipher="x",
                    secret_cipher="x",
                    updated_by="1",
                    **identity,
                )
            )
            for account in ("primary", "other"):
                ident = dict(
                    source_account_ref=account,
                    store_id="CN01",
                    item_id="21805216393",
                    msku="a",
                    local_sku="YC",
                )
                s.execute(
                    WalmartListingDimension.__table__.insert().values(
                        **ident, synced_at=datetime.now(UTC)
                    )
                )
                s.execute(
                    ListingManagementCurrentMart.__table__.insert().values(
                        **ident,
                        calculated_at=datetime.now(UTC),
                        sale_price_amount=23,
                        sale_price_currency_code="USD",
                        strike_price_amount=29,
                        brand="Example",
                    )
                )
            worker.reconcile(
                s,
                sid,
                [
                    dict(
                        **product,
                        variants=[
                            v,
                            dict(id="gid://shopify/ProductVariant/2", sku="b", price="12.00"),
                        ],
                    )
                ],
            )
        client = Mock()
        client.verify.return_value = identity
        monkeypatch.setattr(pricing, "Client", lambda row: client)

        def listing():
            return pricing.listing(req, actor, 1, 50, "pan").data["items"]

        def edit(old="25.00"):
            body = PriceEditRequest(price="31", expected_price=old, currency="USD")
            return pricing.edit(req, sid, "123", vid.split("/")[-1], body, actor, actor)

        assert len(listing()) == 2
        linked = pricing.listing(
            req, actor, 1, 50, "pan", brand=["Vendor"], link_status="linked"
        ).data
        assert linked["total"] == 1
        assert pricing.listing(req, actor, 1, 50, "21805216393").data["total"] == 1
        row = linked["items"][0]
        assert row["stockQuantity"] == 12 and row["images"] == 1
        assert row["imageUrl"] == "https://cdn.shopify.com/1"
        assert row["descriptionTruncated"]
        assert pricing.description(req, sid, "123", actor).data["longDescription"] == "abc" * 1000
        assert len(row["sources"]) == 2
        assert row["sources"][0]["itemId"] == "21805216393"
        assert row["sources"][0]["salePrice"] == "23.0000"
        assert row["sources"][0]["strikePrice"] == "29.0000"
        with monkeypatch.context() as mp:
            repo = Mock()
            mp.setattr(pricing, "RbacRepository", lambda _: repo)
            repo.resolve_business_scope.return_value = {f"shopify:{sid}", "primary"}
            limited = Principal("2", frozenset({pricing.LISTING_VIEW}), False)
            result = pricing.listing(req, limited, 1, 50, "pan", link_status="linked").data
            assert [src["account"] for src in result["items"][0]["sources"]] == ["primary"]
            denied = Principal("3", frozenset(), False)
            assert (
                pricing.listing(req, denied, 1, 50, "pan", link_status="linked").data["total"] == 0
            )
            with pytest.raises(ApiError):
                pricing.description(req, uuid4(), "123", limited)
        assert all(r["canEditPrice"] for r in listing())
        with engine.begin() as rival:
            rival.execute(
                sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": "shopify:" + str(sid)},
            )
            with pytest.raises(ApiError) as exc:
                edit()
            assert exc.value.code == "SHOPIFY_BUSY"

        def response(price):
            return dict(productVariant=dict(v, price=price, product=product))

        client.api.return_value = response("27")
        with pytest.raises(ApiError) as exc:
            edit()
        assert exc.value.code == "SHOPIFY_PRICE_CHANGED_REFRESH"
        client.mutate.assert_not_called()
        client.api.side_effect = [response("25"), response("31")]
        assert edit().data["changed"]
        client.mutate.assert_called_once_with(
            pricing.PRICE, id=gid, v=[dict(id=vid, price="31.00")]
        )
        assert {r["sku"]: r["price"] for r in listing()} == {"a": "31.00", "b": "12.00"}
        with pytest.raises(ApiError):
            edit()
        assert (
            conn.scalar(
                sa.text(
                    "SELECT count(*) FROM biz_config_audit WHERE action='shopify.price.verified' "
                    "AND object_id LIKE :key"
                ),
                dict(key=str(sid) + "%"),
            )
            == 1
        )
        client.api.side_effect = [response("31")]
        client.mutate.side_effect = TimeoutError()
        body = PriceEditRequest(price="43", expected_price="31", currency="USD")
        with pytest.raises(ApiError) as exc:
            pricing.edit(req, sid, "123", vid.split("/")[-1], body, actor, actor)
        assert exc.value.code == "SHOPIFY_PRICE_UNVERIFIED"
        assert client.mutate.call_count == 2
        assert {r["sku"]: r["price"] for r in listing()} == {"a": "31.00", "b": "12.00"}
        with factory.begin() as s:
            s.execute(stores.update().filter_by(id=sid).values(enabled=False))
        assert not any(r["canEditPrice"] for r in listing())
        with pytest.raises(ApiError) as exc:
            edit("31")
        assert exc.value.code == "SHOPIFY_DISABLED"
        tx.rollback()
