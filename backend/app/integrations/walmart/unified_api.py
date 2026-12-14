"""Reusable Walmart read API entrypoint for SZZSBJ (fail-closed).

The historical 192-capability inventory is discovery-only. Calls require a
reviewed built-in contract or SHA256-pinned OpenAPI snapshot, a per-operation
approval, and an independently authorized per-store SCF gateway.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.integrations.walmart.client import WalmartClient, WalmartResult
from app.integrations.walmart.collector import CollectorConfig, WalmartReadCollector
from app.integrations.walmart.contracts import (
    ContractRegistry,
    Operation,
    PreparedRequest,
    with_authorization,
)
from app.integrations.walmart.feeds_catalog import feed_monitor_registry
from app.integrations.walmart.growth_catalog import growth_read_registry
from app.integrations.walmart.insights_catalog import insights_read_registry
from app.integrations.walmart.marketplace_catalog import marketplace_read_registry
from app.integrations.walmart.misc_catalog import misc_read_registry
from app.integrations.walmart.operations_catalog import (
    PROTECTED_WRITE_KEYS,
    operations_read_registry,
    protected_write_registry,
)
from app.integrations.walmart.pagination import PageContract, collect_read_pages
from app.integrations.walmart.payment_catalog import payment_read_registry
from app.integrations.walmart.recon_catalog import recon_read_registry
from app.integrations.walmart.reports_catalog import reports_registry
from app.integrations.walmart.returns_catalog import returns_read_registry
from app.integrations.walmart.sem_catalog import (
    SEM_WRITE_KEYS,
    SEM_WRITE_PERMISSION,
    sem_read_registry,
    sem_write_registry,
)
from app.integrations.walmart.source_catalog_data import load_source_catalog
from app.integrations.walmart.wfs_catalog import wfs_registry
from app.integrations.walmart.wfs_write_catalog import WFS_WRITE_KEYS, wfs_write_registry

MAX_CONTRACT_BYTES = 2 * 1024 * 1024


class WalmartIntegrationError(ValueError):
    """Stable failure codes only; never include contract contents or secrets."""


# Catalog family -> business permission for its read operations (protocol v3).
_READ_FAMILIES: tuple[tuple[Any, str], ...] = (
    (wfs_registry, "wfs"),
    (feed_monitor_registry, "feeds"),
    (marketplace_read_registry, "marketplace"),
    (returns_read_registry, "returns"),
    (operations_read_registry, "operations"),
    # Review Accelerator item list: the one reviewed read-semantic POST (empty body).
    (growth_read_registry, "growth"),
    # Settlement (recon) report dates + JSON pages for payout reconciliation (GET only).
    (recon_read_registry, "recon"),
    # 2026-11-24 second batch (owner: open everything probed OK):
    (reports_registry, "reports"),  # on-request report create (read-semantic POST) + ZIP
    (payment_read_registry, "payment"),
    (insights_read_registry, "insights"),
    (sem_read_registry, "sem"),
    (misc_read_registry, "misc"),
)
WFS_WRITE_PERMISSION = "action:walmart:wfs:shipments:write"
WFS_CANCEL_PERMISSION = "action:walmart:wfs:shipments:cancel"
_WRITE_PERMISSIONS = {
    "wfs_inbound_shipment_cancel": WFS_CANCEL_PERMISSION,
    "inventory_update_single": "action:walmart:inventory:write",
    "price_update_single": "action:walmart:price:write",
    "item_retire": "action:walmart:items:retire",
    "webhook_subscription_status_update": "action:walmart:webhooks:status:write",
}
# Every reviewed write contract: WFS inbound (2026-11) + SEM campaigns (2026-11-24).
ALL_WRITE_KEYS: frozenset[str] = WFS_WRITE_KEYS | SEM_WRITE_KEYS | PROTECTED_WRITE_KEYS
_WRITE_FAMILIES: tuple[tuple[Any, str, frozenset[str], str], ...] = (
    (wfs_write_registry, "wfs", WFS_WRITE_KEYS, WFS_WRITE_PERMISSION),
    (sem_write_registry, "sem", SEM_WRITE_KEYS, SEM_WRITE_PERMISSION),
    (
        protected_write_registry,
        "operations",
        PROTECTED_WRITE_KEYS,
        "action:walmart:operations:write",
    ),
)


@lru_cache(maxsize=1)
def reviewed_registry() -> ContractRegistry:
    """Every reviewed built-in contract, enabled, with family and business permission.

    This is the protocol-v3 registry: being in it means "implemented and contract-checked";
    whether a caller may use an operation is decided by the server-side authorizer (its
    ``permission`` plus store scope), not by per-operation environment allowlists. The
    historical capability catalog stays discovery-only and never becomes an operation.
    """
    operations: dict[str, Operation] = {}
    for factory, family in _READ_FAMILIES:
        keys = frozenset(factory().keys())
        for key, operation in factory(approved_keys=keys)._operations.items():
            if key in operations or operation.is_write:
                raise WalmartIntegrationError("WALMART_OPERATION_COLLISION")
            operations[key] = with_authorization(
                operation, family=family, permission=f"action:walmart:{family}:read"
            )
    for factory, family, keys, default_permission in _WRITE_FAMILIES:
        for key, operation in factory(approved_keys=keys)._operations.items():
            if key in operations or not operation.is_write:
                raise WalmartIntegrationError("WALMART_OPERATION_COLLISION")
            operations[key] = with_authorization(
                operation,
                family=family,
                permission=_WRITE_PERMISSIONS.get(key, default_permission),
            )
    return ContractRegistry(tuple(operations.values()))


def _builtins(
    approved_keys: frozenset[str], approved_write_keys: frozenset[str] = frozenset()
) -> dict[str, Operation]:
    operations: dict[str, Operation] = {}
    for factory, _family in _READ_FAMILIES:
        known = factory().keys()
        accepted = approved_keys.intersection(known)
        for key, operation in factory(approved_keys=frozenset(accepted))._operations.items():
            if key in operations:
                raise WalmartIntegrationError("WALMART_OPERATION_COLLISION")
            operations[key] = operation
    # Write contracts are only ever enabled through the explicit write approval set.
    for factory, _family, keys, _permission in _WRITE_FAMILIES:
        write_accepted = approved_write_keys.intersection(keys)
        for key, operation in factory(approved_keys=write_accepted)._operations.items():
            if key in operations:
                raise WalmartIntegrationError("WALMART_OPERATION_COLLISION")
            operations[key] = operation
    return operations


def load_unified_registry(
    approved_keys: frozenset[str] = frozenset(),
    *,
    contract_file: str | None = None,
    contract_sha256: str | None = None,
    approved_write_keys: frozenset[str] = frozenset(),
) -> ContractRegistry:
    """Build a single registry; no live requests or implicit approvals.

    An additional owner-reviewed OpenAPI 3.x snapshot can provide more
    operations without editing the SDK. Its exact bytes MUST be SHA256-pinned.
    A snapshot may refine a built-in operation only if method/path are equal.
    ``approved_keys`` never enables a write; writes are enabled only through
    ``approved_write_keys`` (reviewed WFS write contracts), and a key listed in
    both sets is rejected.
    """
    if not isinstance(approved_keys, frozenset) or not all(
        isinstance(key, str) for key in approved_keys
    ):
        raise WalmartIntegrationError("WALMART_APPROVED_KEYS_INVALID")
    if not isinstance(approved_write_keys, frozenset) or not all(
        isinstance(key, str) for key in approved_write_keys
    ):
        raise WalmartIntegrationError("WALMART_APPROVED_KEYS_INVALID")
    if approved_write_keys - ALL_WRITE_KEYS or approved_keys & ALL_WRITE_KEYS:
        # A write key is never a read approval, and only reviewed writes can be enabled.
        raise WalmartIntegrationError("WALMART_WRITE_NOT_AUTHORIZED")
    merged = _builtins(approved_keys, approved_write_keys)
    if contract_file is not None or contract_sha256 is not None:
        if (
            not contract_file
            or not isinstance(contract_sha256, str)
            or not re.fullmatch(r"[a-fA-F0-9]{64}", contract_sha256)
        ):
            raise WalmartIntegrationError("CONTRACT_SNAPSHOT_NOT_APPROVED")
        path = Path(contract_file)
        if not path.is_file() or not 0 < path.stat().st_size <= MAX_CONTRACT_BYTES:
            raise WalmartIntegrationError("CONTRACT_SNAPSHOT_NOT_APPROVED")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != contract_sha256.lower():
            raise WalmartIntegrationError("CONTRACT_SNAPSHOT_CHANGED")
        try:
            parsed = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise WalmartIntegrationError("CONTRACT_SNAPSHOT_INVALID") from None
        imported = ContractRegistry.from_openapi(parsed, approved_keys=frozenset())
        for key, op in imported._operations.items():
            existing = merged.get(key)
            if existing is not None and (existing.method != op.method or existing.path != op.path):
                raise WalmartIntegrationError("WALMART_OPERATION_COLLISION")
            # Explicit approval must still be applied to the imported contract.
            merged[key] = Operation(
                key=op.key,
                method=op.method,
                path=op.path,
                fields=op.fields,
                has_body=op.has_body,
                source=op.source,
                enabled=key in approved_keys,
                request_schema=op.request_schema,
                request_content_type=op.request_content_type,
                body_required=op.body_required,
                media_supported=op.media_supported,
                mutating=op.mutating,
            )
    unknown = approved_keys.difference(merged)
    if unknown:
        raise WalmartIntegrationError("WALMART_APPROVED_OPERATION_UNKNOWN")
    if any(
        op.enabled and op.is_write and op.key not in approved_write_keys for op in merged.values()
    ):
        raise WalmartIntegrationError("WALMART_WRITE_NOT_AUTHORIZED")
    return ContractRegistry(tuple(merged.values()))


def capability_summary(registry: ContractRegistry | None = None) -> dict[str, Any]:
    """Describe catalog coverage without conflating discovery and execution."""
    source = load_source_catalog()
    declared = registry or load_unified_registry()
    paths = {(op.method, op.path) for op in declared._operations.values()}
    category_counts = Counter(str(row["category"]) for row in source)
    return {
        "source_capabilities": len(source),
        "physical_endpoints": len({(str(row["method"]), str(row["path"])) for row in source}),
        "historical_categories": dict(category_counts),
        "reviewed_contracts": len(declared.keys()),
        "approved_read_operations": sum(
            op.enabled and not op.is_write for op in declared._operations.values()
        ),
        "historical_paths_with_contract": sum(
            (str(row["method"]), str(row["path"])) in paths for row in source
        ),
        "live_enabled": False,
        "notice": "Catalog coverage and approval are not live API validation.",
    }


def public_contract_coverage() -> dict[str, Any]:
    """Offline coverage of reviewed built-ins, not a platform authorization grant."""
    registry = reviewed_registry()
    operations = [registry.get(key) for key in registry.keys()]
    known = {(op.method, op.path) for op in operations}
    source = {(str(row["method"]).upper(), str(row["path"])) for row in load_source_catalog()}
    exact = source & known
    candidates = []
    unmatched = []
    excluded = []
    for method, path in sorted(source - exact):
        base, _, query = path.partition("?")
        if not re.fullmatch(r"/v3/[A-Za-z0-9_{}./-]+", base) or base == "/v3/token":
            excluded.append({"method": method, "path": path, "reason": "not_public_v3_contract"})
            continue
        shape = re.sub(r"\{[^{}]+\}", "{}", base)
        names = {part.split("=", 1)[0] for part in query.split("&") if part}
        matches = [
            op.key
            for op in operations
            if op.method == method
            and re.sub(r"\{[^{}]+\}", "{}", op.path) == shape
            and names <= {f.name for f in op.fields if f.location == "query"}
        ]
        row = {"method": method, "path": path}
        if matches:
            candidates.append({**row, "candidate_keys": sorted(matches)})
        else:
            unmatched.append(row)
    return {
        "reviewed_by_method": dict(Counter(op.method for op in operations)),
        "reviewed_by_response": dict(Counter(op.response_kind for op in operations)),
        "reviewed_write_by_method": dict(Counter(op.method for op in operations if op.is_write)),
        "historical_exact_path_matches": len(exact),
        "historical_candidate_equivalents": candidates,
        "historical_without_reviewed_contract": unmatched,
        "historical_excluded_from_public_v3": excluded,
        "historical_path_total": len(source),
        "live_validated": False,
        "notice": "Reviewed contract coverage is not live authorization or production readiness.",
    }


class WalmartReadAPI:
    """One business-facing read API; gateway/store/contract policy stay external."""

    def __init__(self, client: WalmartClient) -> None:
        self._client = client

    def prepare(
        self, store_code: str, operation: str, *, params: Mapping[str, Any] | None = None
    ) -> PreparedRequest:
        request = self._client.prepare(store_code, operation, params=params, allow_writes=False)
        if request.is_write:
            raise WalmartIntegrationError("WALMART_WRITE_NOT_AUTHORIZED")
        return request

    def call(
        self, store_code: str, operation: str, *, params: Mapping[str, Any] | None = None
    ) -> WalmartResult:
        self.prepare(store_code, operation, params=params)
        return self._client.call(store_code, operation, params=params, allow_writes=False)

    def pages(
        self,
        store_code: str,
        *,
        contract: PageContract,
        params: Mapping[str, Any] | None = None,
        page_size: int = 50,
        max_pages: int = 50,
        max_items: int = 2500,
        retry_attempts: int = 1,
    ) -> tuple[dict[str, Any], ...]:
        self.prepare(store_code, contract.operation, params=params)
        return collect_read_pages(
            self._client,
            store_code=store_code,
            contract=contract,
            params=params,
            page_size=page_size,
            max_pages=max_pages,
            max_items=max_items,
            retry_attempts=retry_attempts,
        )

    def original_worker(
        self,
        store_code: str,
        *,
        endpoints: tuple[str, ...],
        from_date: Any,
        to_date: Any,
        gtin_items: Any = None,
        config: CollectorConfig | None = None,
    ) -> dict[str, Any]:
        """Reuse the existing four-endpoint collector and its artifact checks."""
        return WalmartReadCollector(self._client, store_code=store_code, config=config).collect(
            endpoints=endpoints,
            from_date=from_date,
            to_date=to_date,
            gtin_items=gtin_items,
        )


class WalmartWriteAPI:
    """Business-facing write entry point: mutating operations only, approval_ref mandatory.

    The gateway re-checks store, operation and approval inside the cloud executor; this
    class only guarantees that a write can never be issued through the read API by
    accident and that every call carries an audit reference.
    """

    def __init__(self, client: WalmartClient) -> None:
        self._client = client

    def prepare(
        self,
        store_code: str,
        operation: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
    ) -> PreparedRequest:
        request = self._client.prepare(
            store_code, operation, params=params, body=body, allow_writes=True
        )
        if not request.is_write:
            raise WalmartIntegrationError("WALMART_WRITE_API_READ_OPERATION")
        return request

    def call(
        self,
        store_code: str,
        operation: str,
        *,
        approval_ref: str,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
    ) -> WalmartResult:
        if not isinstance(approval_ref, str) or not 1 <= len(approval_ref) <= 128:
            raise WalmartIntegrationError("WALMART_WRITE_APPROVAL_REQUIRED")
        self.prepare(store_code, operation, params=params, body=body)
        return self._client.call(
            store_code,
            operation,
            params=params,
            body=body,
            allow_writes=True,
            approval_ref=approval_ref,
        )
