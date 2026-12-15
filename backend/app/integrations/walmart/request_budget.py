"""Conservative aggregate admission ceiling for reviewed gateway calls."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.integrations.walmart import provider_rate
from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.contracts import PreparedRequest

ENV_LIMIT = "SZZSBJ_WALMART_REQUEST_BUDGET_LIMIT"
ENV_WINDOW = "SZZSBJ_WALMART_REQUEST_BUDGET_WINDOW_MS"
ENV_REDIS = "SZZSBJ_WALMART_REQUEST_BUDGET_REDIS_URL"
_KEY = "walmart:global:request_budget:v1"

# No store, credential, route or operation dimension. The record must already exist.
# Missing, malformed or inconsistent state is never automatically recreated.
_CLAIM = """
local v = redis.call('HMGET', KEYS[1], 'limit', 'window_ms', 'start_ms', 'last_ms', 'used')
local limit = tonumber(v[1])
local window = tonumber(v[2])
local start = tonumber(v[3])
local last = tonumber(v[4])
local used = tonumber(v[5])
if not limit or not window or not start or not last or not used then return -1 end
if limit ~= tonumber(ARGV[1]) or window ~= tonumber(ARGV[2]) then return -1 end
if start < 0 or last < start or used < 0 or used > limit
   or start % 1 ~= 0 or last % 1 ~= 0 or used % 1 ~= 0 then return -1 end
if redis.call('PTTL', KEYS[1]) ~= -1 then return -1 end
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
if now < last then return -1 end
if now - start >= window then start = now; used = 0 end
if used >= limit then
    redis.call('HSET', KEYS[1], 'last_ms', now)
    return 0
end
redis.call('HSET', KEYS[1], 'start_ms', start, 'last_ms', now, 'used', used + 1)
return 1
"""


class RequestBudgetError(RuntimeError):
    """Stable rejection without backend details."""


@dataclass(frozen=True, slots=True)
class BudgetConfig:
    limit: int
    window_ms: int
    redis_url: str = field(repr=False)


def _check_bounds(limit: int, window_ms: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 1_000_000:
        raise RequestBudgetError("WALMART_BUDGET_CONFIG_INVALID")
    if type(window_ms) is not int or not 1_000 <= window_ms <= 86_400_000:
        raise RequestBudgetError("WALMART_BUDGET_CONFIG_INVALID")


def parse_budget_config(env: Mapping[str, str]) -> BudgetConfig | None:
    """Pure configuration validation; no network or credential disclosure."""
    keys = (ENV_LIMIT, ENV_WINDOW, ENV_REDIS)
    if not any(key in env for key in keys):
        return None
    try:
        limit, window, url = (env[key] for key in keys)
        if not re.fullmatch(r"[0-9]{1,9}", limit) or not re.fullmatch(r"[0-9]{1,9}", window):
            raise ValueError
        if not url or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
            raise ValueError
        parts = urlsplit(url)
        if (
            parts.scheme not in ("redis", "rediss")
            or not parts.hostname
            or parts.port == 0
            or parts.query
            or parts.fragment
            or not re.fullmatch(r"(?:/[0-9]+)?", parts.path)
        ):
            raise ValueError
        _check_bounds(int(limit), int(window))
        return BudgetConfig(int(limit), int(window), url)
    except (KeyError, ValueError, TypeError):
        raise RequestBudgetError("WALMART_BUDGET_CONFIG_INVALID") from None


class SharedRequestBudget:
    """Fixed-window global ceiling, not an official provider quota guarantee."""

    def __init__(self, redis_client: Any, *, limit: int, window_ms: int) -> None:
        _check_bounds(limit, window_ms)
        self._redis = redis_client
        self._limit = limit
        self._window_ms = window_ms

    def claim(self) -> None:
        try:
            result = self._redis.eval(_CLAIM, 1, _KEY, self._limit, self._window_ms)
        except Exception:
            raise RequestBudgetError("WALMART_BUDGET_UNAVAILABLE") from None
        if type(result) is int and result == 1:
            return
        if type(result) is int and result == 0:
            raise RequestBudgetError("WALMART_BUDGET_EXHAUSTED")
        raise RequestBudgetError("WALMART_BUDGET_UNAVAILABLE")


    def claim_operation(self, store: str, request: PreparedRequest) -> None:
        if request.wire is None:
            return
        try:
            result = provider_rate.claim(self._redis, store, request)
        except Exception:
            raise RequestBudgetError("WALMART_RATE_UNAVAILABLE") from None
        if type(result) is int and result == 1:
            return
        if type(result) is int and result == 0:
            raise RequestBudgetError("WALMART_RATE_EXHAUSTED")
        raise RequestBudgetError("WALMART_RATE_UNAVAILABLE")

    def observe_operation(
        self, store: str, request: PreparedRequest, result: WalmartResult
    ) -> None:
        if request.wire is None:
            return
        try:
            observed = provider_rate.observe(self._redis, store, request, result)
            if type(observed) is not int or observed != 1:
                raise ValueError
        except Exception:
            raise RequestBudgetError("WALMART_RATE_UNAVAILABLE") from None


def budget_from_env(env: Mapping[str, str]) -> SharedRequestBudget | None:
    config = parse_budget_config(env)
    if config is None:
        return None
    try:
        from redis import Redis

        client = Redis.from_url(
            config.redis_url,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    except Exception:
        raise RequestBudgetError("WALMART_BUDGET_CONFIG_INVALID") from None
    return SharedRequestBudget(client, limit=config.limit, window_ms=config.window_ms)
