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
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.integrations.walmart.client import WalmartClient, WalmartResult
from app.integrations.walmart.cloud_contracts import (
    ALL_WRITE_KEYS as ALL_WRITE_KEYS,
)
from app.integrations.walmart.cloud_contracts import (
    READ_FAMILIES as _READ_FAMILIES,
)
from app.integrations.walmart.cloud_contracts import (
    WFS_CANCEL_PERMISSION as WFS_CANCEL_PERMISSION,
)
from app.integrations.walmart.cloud_contracts import (
    WFS_WRITE_PERMISSION as WFS_WRITE_PERMISSION,
)
from app.integrations.walmart.cloud_contracts import (
    WRITE_FAMILIES as _WRITE_FAMILIES,
)
from app.integrations.walmart.cloud_contracts import (
    WRITE_PERMISSIONS as _WRITE_PERMISSIONS,
)
from app.integrations.walmart.collector import CollectorConfig, WalmartReadCollector
from app.integrations.walmart.contracts import (
    ContractRegistry,
    Operation,
    PreparedRequest,
    with_authorization,
)
from app.integrations.walmart.operations_catalog import PROTECTED_WRITE_KEYS as PROTECTED_WRITE_KEYS
from app.integrations.walmart.pagination import PageContract, collect_read_pages
from app.integrations.walmart.provider_rate_catalog import RATE_PROFILES
from app.integrations.walmart.sem_catalog import SEM_WRITE_KEYS as SEM_WRITE_KEYS
from app.integrations.walmart.sem_catalog import SEM_WRITE_PERMISSION as SEM_WRITE_PERMISSION
from app.integrations.walmart.source_catalog_data import load_source_catalog
from app.integrations.walmart.wfs_write_catalog import WFS_WRITE_KEYS as WFS_WRITE_KEYS

MAX_CONTRACT_BYTES = 2 * 1024 * 1024


class WalmartIntegrationError(ValueError):
    """Stable failure codes only; never include contract contents or secrets."""


@lru_cache(maxsize=1)
def reviewed_registry() -> ContractRegistry:
    """Every reviewed built-in contract, enabled, with family and business permission.

    This is the protocol-v3 registry: being in it means "implemented and contract-checked";
    whether a caller may use an operation is decided by the server-side authorizer (its
    ``permission`` plus store scope), not by per-operation environment allowlists. The
    historical capability catalog stays discovery-only and never becomes an operation.
    """
    if PROTECTED_WRITE_KEYS - _WRITE_PERMISSIONS.keys():
        raise WalmartIntegrationError("WALMART_WRITE_PERMISSION_REQUIRED")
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
    for key, op in operations.items():
        if op.wire is not None:
            continue
        profile = RATE_PROFILES.get(key)
        if not profile or profile[:2] != (op.method, op.path) or not profile[2]:
            raise WalmartIntegrationError("WALMART_RATE_RULE_REQUIRED")
        operations[key] = replace(op, rate_rules=[dict(rule) for rule in profile[2]])
    # Independently reviewed main-side extensions do not enter the SCF bundle.
    from app.integrations.walmart.public_catalog import reviewed_public_operations

    for operation in reviewed_public_operations():
        if operation.key in operations:
            raise WalmartIntegrationError("WALMART_OPERATION_COLLISION")
        if (
            operation.wire is None
            or not operation.enabled
            or not operation.family
            or not operation.permission
            or not operation.source
            or operation.source == "unverified"
        ):
            raise WalmartIntegrationError("WALMART_CONTRACT_NOT_REVIEWED")
        operations[operation.key] = operation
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
