"""Main-server V3 transport candidate: SCF sealed grant, then fixed-store SSH.

This is a transport adapter, not an activation switch or a new approval service.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import PreparedRequest, canonical_json
from app.integrations.walmart.scf_bridge import OwnerApproval, ProtectedScfBridge
from app.integrations.walmart.store_server.child_read_exec import (
    OPERATIONS as COLLECTION_OPERATIONS,
)
from app.integrations.walmart.store_server.transport import (
    PMC_OPERATIONS,
    REPORT_OPERATIONS,
    Runner,
    StoreServerUnavailable,
    _ssh,
    parse_hosts,
    run_ssh,
)
from app.integrations.walmart.store_server.v3_admission import ChildRouteInvoker
from app.integrations.walmart.tencent_scf import TencentScfInvoker

CHILD_COMMAND = "walmart-child-v3"
CHILD_ALIAS = "protected-child"


class ChildSshInvoker:
    """Only a fixed command and opaque stdin; owner must enforce SSH forced-command."""

    def __init__(self, alias: str, *, runner: Runner = run_ssh, timeout: int = 120) -> None:
        self._alias = alias
        self._run = runner
        self._timeout = timeout

    def invoke(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        rc, raw = self._run(
            _ssh(self._alias, CHILD_COMMAND),
            data=canonical_json(dict(payload)).decode("utf-8") + "\n",
            timeout=self._timeout,
        )
        try:
            result = json.loads(raw)
            if not isinstance(result, dict) or rc != 0:
                raise ValueError
        except (ValueError, TypeError):
            raise StoreServerUnavailable("WFS_STORE_SERVER_NO_REPLY") from None
        return result


class V3StoreServerTransport:
    def __init__(
        self,
        *,
        hosts: Mapping[str, str],
        cloud_api: Any,
        signer: ContractSigner,
        owner_approval: OwnerApproval,
        operations: frozenset[str],
        runner: Runner = run_ssh,
        timeout: int = 120,
        enabled: Callable[[], bool] | None = None,
    ) -> None:
        hosts = parse_hosts(json.dumps(dict(hosts)))
        if (
            not hosts
            or not operations
            or not operations <= PMC_OPERATIONS | REPORT_OPERATIONS | COLLECTION_OPERATIONS
            or not callable(owner_approval)
            or type(timeout) is not int
            or not 1 <= timeout <= 300
        ):
            raise StoreServerUnavailable("WFS_STORE_SERVER_V3_REQUIRED")
        self._operations = operations
        self._enabled = enabled
        self._routes: dict[str, tuple[TencentScfInvoker, ChildSshInvoker]] = {}
        self._bridges: dict[str, ProtectedScfBridge] = {}
        for store, alias in hosts.items():
            function = f"szzsbj-walmart-{store.lower()}-token-broker"
            broker = TencentScfInvoker(cloud_api, function_name=function, qualifier=CHILD_ALIAS)
            child = ChildSshInvoker(alias, runner=runner, timeout=timeout)
            self._routes[store] = broker, child
            self._bridges[store] = ProtectedScfBridge(
                ChildRouteInvoker(broker.invoke, child.invoke),
                version=3,
                signer=signer,
                function_name=function,
                owner_approval=owner_approval,
            )

    @property
    def stores(self) -> frozenset[str]:
        return frozenset(self._routes)

    def _require_enabled(self) -> None:
        if self._enabled is not None and not self._enabled():
            raise StoreServerUnavailable("WFS_STORE_SERVER_V3_REQUIRED")

    def readiness(self, store_code: str) -> None:
        self._require_enabled()
        route = self._routes.get(store_code)
        if route is None:
            raise StoreServerUnavailable("WFS_STORE_SERVER_NOT_ROUTED")
        health = {"operation": "health", "store_code": store_code}
        try:
            for endpoint, status in zip(
                route, ("CHILD_BROKER_CONFIGURED", "CHILD_EXECUTOR_CONFIGURED"), strict=True
            ):
                if endpoint.invoke(health) != {
                    "success": True,
                    "status": status,
                    "store_code": store_code,
                }:
                    raise ValueError
        except Exception:
            raise StoreServerUnavailable("WFS_STORE_SERVER_V3_REQUIRED") from None

    def execute(
        self,
        *,
        store_code: str,
        request: PreparedRequest,
        approval_ref: str | None,
        actor: Mapping[str, str] | None = None,
    ) -> WalmartResult:
        self._require_enabled()
        bridge = self._bridges.get(store_code)
        if bridge is None:
            raise StoreServerUnavailable("WFS_STORE_SERVER_NOT_ROUTED")
        if request.key not in self._operations:
            raise StoreServerUnavailable("WFS_STORE_SERVER_OPERATION_DENIED")
        reply = bridge.execute(
            store_code=store_code, request=request, approval_ref=approval_ref, actor=actor
        )
        return WalmartResult(
            status_code=reply.status_code,
            data=reply.data,
            provider_error=reply.provider_error,
            content_type=reply.content_type,
            pdf=reply.pdf,
            zip_bytes=reply.zip_bytes,
            report_request_id=reply.report_request_id,
            request_id=reply.request_id,
        )
