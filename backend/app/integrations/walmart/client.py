"""SZZSBJ-facing Walmart SDK facade.

No real transport is bundled. Only owner-approved gateway implementations may
execute requests, and gateway MUST re-authorize store and operation independently.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.integrations.walmart.contracts import ContractRegistry, PreparedRequest
from app.integrations.walmart.planner import STORE_ROUTES, WalmartPlanError

WriteGuard = Callable[[], float]


class WriteLeaseLost(RuntimeError):
    """Local ownership failure. Never translate this into a platform response."""


def remaining_seconds(guard: WriteGuard | None) -> float:
    if guard is not None:
        try:
            seconds = guard()
            if type(seconds) in (float, int) and math.isfinite(seconds) and seconds > 0:
                return seconds
        except WriteLeaseLost:
            raise
        except Exception:
            pass
    raise WriteLeaseLost("SYNC_LOCK_LEASE_LOST")


def write_options(actor, method, guard):
    """Forward the local lease capability only on PMC writes, never into the signed event."""
    if actor and actor.get("uid") == "pmc-wfs-creation" and method != "GET":
        remaining_seconds(guard)
        return {"write_guard": guard}
    return {}


@dataclass(frozen=True, slots=True)
class WalmartResult:
    status_code: int
    data: Any
    # Write path (bridge protocol v2): Walmart's error body on a non-2xx answer, and the
    # decoded PDF for label operations. Read callers never see these populated.
    provider_error: Any = None
    content_type: str = "application/json"
    pdf: bytes | None = None
    # 店铺子服务器线路的报表下载（2026-12-12）：ZIP 原始字节；其他调用方永远是 None
    zip_bytes: bytes | None = None
    report_request_id: str | None = None
    # Verified SCF request correlation ID; not the provider's report request ID.
    request_id: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    file_bytes: bytes | None = None
    verification_required: bool = False

    @property
    def ok(self) -> bool:
        return self.http_ok and not self.verification_required

    @property
    def http_ok(self) -> bool:
        return 200 <= self.status_code < 300


class ProtectedGateway(Protocol):
    """Protected remote execution contract; no credential or token response."""

    def execute(
        self,
        *,
        store_code: str,
        request: PreparedRequest,
        approval_ref: str | None,
        actor: Mapping[str, str] | None = None,
        write_guard: WriteGuard | None = None,
    ) -> WalmartResult: ...


class WalmartClient:
    """A uniform API entry point, disabled until a protected gateway is provided."""

    def __init__(
        self,
        registry: ContractRegistry,
        *,
        allowed_stores: frozenset[str] = frozenset(),
        configured_stores: frozenset[str] = frozenset(),
        gateway: ProtectedGateway | None = None,
    ) -> None:
        self.registry = registry
        self.allowed_stores = allowed_stores
        self.configured_stores = configured_stores
        self.gateway = gateway

    def prepare(
        self,
        store_code: str,
        operation: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        allow_writes: bool = False,
    ) -> PreparedRequest:
        self._validate_store(store_code)
        return self.registry.prepare(operation, params=params, body=body, allow_writes=allow_writes)

    def call(
        self,
        store_code: str,
        operation: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        allow_writes: bool = False,
        approval_ref: str | None = None,
        actor: Mapping[str, str] | None = None,
        write_guard: WriteGuard | None = None,
    ) -> WalmartResult:
        self._validate_store(store_code)
        request = self.registry.prepare(
            operation, params=params, body=body, allow_writes=allow_writes
        )
        if request.is_write and not approval_ref:
            raise WalmartPlanError("WALMART_WRITE_APPROVAL_REQUIRED")
        if self.gateway is None:
            raise WalmartPlanError("WALMART_PROTECTED_GATEWAY_UNAVAILABLE")
        if actor is None:
            # Legacy gateways (protocol v1/v2) do not take an actor.
            return self.gateway.execute(
                store_code=store_code, request=request, approval_ref=approval_ref
            )
        return self.gateway.execute(
            store_code=store_code,
            request=request,
            approval_ref=approval_ref,
            actor=actor,
            **write_options(actor, request.method, write_guard),
        )

    def _validate_store(self, store_code: str) -> None:
        if store_code not in STORE_ROUTES:
            raise WalmartPlanError("WALMART_STORE_UNKNOWN")
        if store_code not in self.allowed_stores:
            raise WalmartPlanError("WALMART_STORE_FORBIDDEN")
        # CN2502 is eligible but cannot run without its own egress.
        if STORE_ROUTES[store_code][1] is None and store_code not in self.configured_stores:
            raise WalmartPlanError("WALMART_EXIT_UNAVAILABLE")
