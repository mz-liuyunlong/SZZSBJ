from unittest.mock import Mock

from app.modules.shopify import catalog, client, operations


def test_paginated_media_and_variants():
    def connection(nodes, cursor=None):
        return dict(nodes=nodes, pageInfo=dict(hasNextPage=bool(cursor), endCursor=cursor))

    def photo(name):
        return dict(status="READY", image={"url": "https://cdn.shopify.com/" + name})

    p = dict(
        id="P", variants=connection([dict(id="v1")], "vc"), media=connection([photo("a")], "mc")
    )
    api = object.__new__(client.Client)
    api.pub = "online"
    api.api = Mock(
        side_effect=[
            dict(products=connection([p])),
            dict(product=dict(variants=connection([dict(id="v2")]))),
            dict(
                product=dict(
                    media=connection(
                        [photo("b"), dict(status="FAILED"), dict(status="READY"), photo("a")]
                    )
                )
            ),
        ]
    )
    (product,) = api.products()
    assert [v["id"] for v in product["variants"]] == ["v1", "v2"]
    assert [call.kwargs["c"] for call in api.api.call_args_list] == [None, "vc", "mc"]
    assert catalog.images(product, photo("b")) == dict(
        images=2, imageUrl="https://cdn.shopify.com/b"
    )
    for q in (client.PRODUCTS, operations.GET):
        assert all(
            k in q
            for k in (
                "descriptionHtml",
                "inventoryItem{tracked}",
                "inventoryQuantity",
                "vendor",
                "publishedAt",
                "compareAtPrice",
                "image{url}",
            )
        )
    assert "inventoryQuantity" in client.VARIANTS


def test_stock_and_description():
    v = dict(inventoryItem={"tracked": False}, inventoryQuantity=0)
    assert catalog.stock(v)["stockQuantity"] is None
    v["inventoryItem"]["tracked"] = True
    assert catalog.stock(v)["stockStatus"] == "outofstock"
    v["inventoryPolicy"] = "CONTINUE"
    assert catalog.stock(v)["stockStatus"] == "onbackorder"
    assert catalog.description("<p>nice</p>" * 5)["pointCount"] == 5


def test_identity_and_variant_isolation():
    index = catalog.ListingIndex()
    a, b = "21805216393", "21805216394"
    index.items = {a: [1], b: [2]}
    index.local["yc"] = {a, b}
    index.exact["yc-1a"] = {a}
    p = dict(variants=[{}], handle="pan")
    assert index.match(p, "YC", None) == ([], "SHOPIFY_IDENTITY_REVIEW")
    assert index.match(p, "YC-1A", None) == ([1], None)
    assert index.match(p, "YC", b) == ([2], None)
    assert index.match(p, "", None) == ([], "SKU_EMPTY")
    p["tags"] = ["wm-" + b]
    assert index.match(p, "", None) == ([2], None)
    assert index.match(p, a, None) == ([], "SHOPIFY_IDENTITY_REVIEW")
    p["variants"].append({})
    assert index.match(p, a, None) == ([1], None)
    assert not index.match(p, "", b)[0]
