"""SZZSBJ Walmart read-only API factory.

The server may call SCF with temporary Tencent identity, but it never reads
Walmart credentials, Walmart tokens, or store-specific SSM secrets.
"""

from __future__ import annotations

from typing import Any, Protocol

from app.integrations.walmart.client import WriteGuard, remaining_seconds
from app.integrations.walmart.tencent_api import (
    DEFAULT_TC_TIMEOUT_SECONDS,
    MAX_BYTES,
    TemporaryTencentIdentity,
    TencentApiClient,
    guarded_options,
)


class IdentityProvider(Protocol):
    def get_identity(self) -> TemporaryTencentIdentity: ...


class RefreshingScfApi(TencentApiClient):
    """Request fresh-or-cached account B identity for each SCF invocation."""

    def __init__(
        self,
        provider: IdentityProvider,
        *,
        scf_response_limit: int = MAX_BYTES,
        scf_read_timeout: float = DEFAULT_TC_TIMEOUT_SECONDS,
    ) -> None:
        self._provider = provider
        self._scf_response_limit = scf_response_limit
        self._scf_read_timeout = scf_read_timeout

    def request(
        self, service: str, payload: dict[str, Any], *, write_guard: WriteGuard | None = None
    ) -> dict[str, Any]:
        if service != "scf":
            raise ValueError("SCF_ONLY")
        guarded_options(payload, write_guard)
        identity = self._provider.get_identity()
        options = {}
        if write_guard is not None:
            remaining_seconds(write_guard)
            options["write_guard"] = write_guard
        if (
            self._scf_response_limit == MAX_BYTES
            and self._scf_read_timeout == DEFAULT_TC_TIMEOUT_SECONDS
        ):
            return TencentApiClient(identity).request("scf", payload, **options)
        return TencentApiClient(
            identity,
            scf_response_limit=self._scf_response_limit,
            scf_read_timeout=self._scf_read_timeout,
        ).request("scf", payload, **options)
