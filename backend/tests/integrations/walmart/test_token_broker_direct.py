"""Token 云函数「直接取 Token」模式（C2c，owner opt-in）：离线测试。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.integrations.walmart import token_broker
from app.integrations.walmart.https_transport import ClientCredentials
from app.integrations.walmart.token_broker import TokenBrokerRejected, issue_store_token

EVENT = {"version": 1, "operation": "issue_store_token", "store_code": "HK2612"}


class Secrets:
    def __init__(self):
        self.calls = []

    def get_store_credentials(self, store):
        self.calls.append(store)
        return ClientCredentials("dummy-client", "dummy-secret")


def test_unknown_egress_is_refused_before_reading_the_secret():
    secrets = Secrets()
    with pytest.raises(TokenBrokerRejected, match="TOKEN_APPROVED_EGRESS_REQUIRED"):
        issue_store_token(EVENT, bound_store="HK2612", secret_resolver=secrets, egress="anything")
    assert secrets.calls == []


def test_direct_mode_fetches_only_the_token_without_a_proxy(monkeypatch):
    seen = {}

    class Client:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, **kwargs):
            seen["url"] = url
            return Mock(
                status_code=200,
                content=b"{}",
                json=lambda: {"access_token": "dummy-short-token", "expires_in": 900},
            )

    monkeypatch.setattr(token_broker.httpx, "Client", Client)
    item = issue_store_token(
        EVENT, bound_store="HK2612", secret_resolver=Secrets(), egress=token_broker.DIRECT_EGRESS
    )
    assert item["store_code"] == "HK2612" and item["expires_in"] == 900
    assert seen["proxy"] is None and seen["trust_env"] is False
    assert seen["follow_redirects"] is False
    assert seen["url"] == "https://marketplace.walmartapis.com/v3/token"


def test_private_mode_still_requires_a_proxy():
    secrets = Secrets()
    with pytest.raises(TokenBrokerRejected, match="TOKEN_APPROVED_EGRESS_REQUIRED"):
        issue_store_token(EVENT, bound_store="HK2612", secret_resolver=secrets)
    assert secrets.calls == []
