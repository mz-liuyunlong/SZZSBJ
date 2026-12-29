from unittest.mock import Mock

import pytest

from app.modules.shopify.client import INFO, PUBS, Client, Fault


def publication(number, title, auto=False):
    return {
        "id": f"gid://shopify/Publication/{number}",
        "catalog": {"title": title},
        "autoPublish": auto,
    }


def client_for(*channels):
    host = "example.myshopify.com"
    client = Client(dict(host=host, shop_gid=None, publication=None))

    def api(query, c=None):
        if query == INFO:
            return {
                "shop": {
                    "myshopifyDomain": host,
                    "id": "gid://shopify/Shop/1",
                    "currencyCode": "USD",
                    "primaryDomain": {"host": "example.com"},
                },
                "currentAppInstallation": {
                    "accessScopes": [{"handle": "write_products"}, {"handle": "write_publications"}]
                },
            }
        assert query == PUBS
        i = int(c or 0)
        return {
            "publications": {
                "nodes": [channels[i]],
                "pageInfo": {"hasNextPage": i + 1 < len(channels), "endCursor": str(i + 1)},
            }
        }

    client.api = Mock(side_effect=api)
    return client


@pytest.mark.parametrize("title", [" Online STORE ", "Channel Catalog 42 for Online Store"])
def test_selects_online_store_across_pages(title):
    client = client_for(
        publication(11, "Channel Catalog 11 for Point of Sale"),
        publication(42, title),
        publication(13, "Channel Catalog 13 for Shop"),
    )
    assert client.verify()["publication"] == client.pub == "gid://shopify/Publication/42"


@pytest.mark.parametrize(
    "channels",
    [
        [publication(1, "Channel Catalog 1 for Shop"), publication(2, "Point of Sale")],
        [publication(1, "Channel Catalog 2 for Online Store")],
        [publication(1, "Channel Catalog 1 for Online Store Preview")],
        [publication(1, "Custom Online Store")],
        [publication(1, "Channel Catalog 1 for Online Store"), publication(2, "Online Store")],
        [publication(1, "Channel Catalog 1 for Online Store", True)],
        [publication(1, "Channel Catalog 1 for Online Store"), publication(2, "Shop", True)],
    ],
)
def test_rejects_unsafe_channels(channels):
    client = client_for(*channels)
    with pytest.raises(Fault, match="SHOPIFY_CHANNEL_UNSAFE"):
        client.verify()
    assert client.pub is None
