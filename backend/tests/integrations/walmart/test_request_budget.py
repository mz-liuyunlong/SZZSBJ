"""Offline request ceiling tests; no Redis or provider connection."""

from __future__ import annotations

from typing import Any

import pytest

from app.integrations.walmart.request_budget import (
    ENV_LIMIT,
    ENV_REDIS,
    ENV_WINDOW,
    RequestBudgetError,
    SharedRequestBudget,
    parse_budget_config,
)


class FakeRedis:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[Any, ...]] = []

    def eval(self, *args: Any) -> Any:
        self.calls.append(args)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_absent_config_preserves_legacy() -> None:
    assert parse_budget_config({}) is None


def test_complete_config_does_not_disclose_url() -> None:
    config = parse_budget_config(
        {ENV_LIMIT: "10", ENV_WINDOW: "60000", ENV_REDIS: "rediss://:synthetic@localhost/0"}
    )
    assert config is not None
    assert config.limit == 10
    assert config.window_ms == 60000
    assert "synthetic" not in repr(config)


@pytest.mark.parametrize(
    "changes",
    [
        {ENV_LIMIT: "0"},
        {ENV_LIMIT: "1.5"},
        {ENV_WINDOW: "999"},
        {ENV_WINDOW: "86400001"},
        {ENV_REDIS: "https://localhost"},
        {ENV_REDIS: "redis://localhost/0?ssl_cert_reqs=none"},
        {ENV_REDIS: "redis://localhost:0"},
        {ENV_REDIS: ""},
    ],
)
def test_invalid_config(changes: dict[str, str]) -> None:
    env = {ENV_LIMIT: "10", ENV_WINDOW: "60000", ENV_REDIS: "redis://localhost/0"}
    with pytest.raises(RequestBudgetError, match="WALMART_BUDGET_CONFIG_INVALID"):
        parse_budget_config(env | changes)


def test_partial_config_is_denied() -> None:
    with pytest.raises(RequestBudgetError, match="WALMART_BUDGET_CONFIG_INVALID"):
        parse_budget_config({ENV_LIMIT: "10"})


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (0, "WALMART_BUDGET_EXHAUSTED"),
        (-1, "WALMART_BUDGET_UNAVAILABLE"),
        (None, "WALMART_BUDGET_UNAVAILABLE"),
        (True, "WALMART_BUDGET_UNAVAILABLE"),
        (RuntimeError("synthetic private backend diagnostic"), "WALMART_BUDGET_UNAVAILABLE"),
    ],
)
def test_denial_is_fail_closed(response: Any, expected: str) -> None:
    budget = SharedRequestBudget(FakeRedis(response), limit=10, window_ms=60000)
    with pytest.raises(RequestBudgetError, match=expected) as caught:
        budget.claim()
    assert "synthetic" not in str(caught.value)


def test_claim_has_one_fixed_scope() -> None:
    redis = FakeRedis(1)
    budget = SharedRequestBudget(redis, limit=10, window_ms=60000)
    budget.claim()
    budget.claim()
    assert len(redis.calls) == 2
    assert redis.calls[0] == redis.calls[1]
    assert redis.calls[0][1:] == (1, "walmart:global:request_budget:v1", 10, 60000)
