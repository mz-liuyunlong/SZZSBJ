"""Fail-closed per-store SCF entrypoint for approved Walmart operations.

Owner must deploy *one bound function and restricted role per store*. This
module does not grant access to SSM, install a proxy, or enable live mode.
New executors default to signed V3 and shared policy. Public keys, shared replay,
store-bound credentials, independently approved VPC egress and live mode are
still required. Writes additionally require a write ceiling and independent approval.
Packaged allowlists and older protocols belong to explicitly selected compatibility
deployments. Never select them after an admission or configuration failure.

Protocol v4 authenticates trusted internal requests with the same public keys
and per-store binding. Legacy mode preserves historical behavior; the explicit
restricted-read policy denies writes and legacy protocols, requires shared replay,
and applies a cloud-owned exact path/query-key allowlist. The existing live mode
and approved network route remain required.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.integrations.walmart import public_wire
from app.integrations.walmart.cloud_contracts import (
    ALL_WRITE_KEYS,
    LEGACY_WRITE_KEYS,
    READ_FACTORIES,
    WRITE_FAMILIES,
    builtin_for,
)
from app.integrations.walmart.cloud_executor import RISK_LEVELS, WalmartCloudExecutor
from app.integrations.walmart.cloud_safety import (
    CloudSafetyGate,
    security_mode,
    shared_contract_scope,
)
from app.integrations.walmart.contract_signing import (
    ContractVerifier,
    FileReplayStore,
    MemoryReplayStore,
    RedisReplayStore,
    ReplayStore,
    contract_risk,
    risk_for,
)
from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    Operation,
    PreparedRequest,
    sha256_hex,
)
from app.integrations.walmart.direct_readonly_transport import WalmartDirectReadOnlyTransport
from app.integrations.walmart.generic_executor import execute_generic_event
from app.integrations.walmart.generic_protocol import VERSION as GENERIC_VERSION
from app.integrations.walmart.generic_protocol import prepare_generic, validate_path
from app.integrations.walmart.generic_transport import WalmartGenericTransport
from app.integrations.walmart.https_transport import WalmartHttpsTransport
from app.integrations.walmart.tencent_api import TemporaryTencentIdentity, TencentApiClient
from app.integrations.walmart.tencent_ssm import TencentSsmResolver

MAX_CONTRACT_BYTES = 2 * 1024 * 1024
_STORE_PATTERN = re.compile(r"^(?:HK|CN)[0-9]{4}$")
LIVE_MODE_READ_ONLY = "owner-approved-read-only"
LIVE_MODE_READ_WRITE = "owner-approved-read-write"
PUBLIC_KEYS_ENV = "SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS"
MAX_RISK_ENV = "SZZSBJ_WALMART_MAX_RISK"
EGRESS_MODE_ENV = "SZZSBJ_WALMART_EGRESS_MODE"
DIRECT_APPROVED_ENV = "SZZSBJ_WALMART_DIRECT_PUBLIC_APPROVED"
DIRECT_PROTECTED_APPROVED_ENV = "SZZSBJ_WALMART_DIRECT_PROTECTED_APPROVED"
GENERIC_POLICY_ENV = "SZZSBJ_WALMART_GENERIC_POLICY"
GENERIC_READ_PATHS_ENV = "SZZSBJ_WALMART_GENERIC_APPROVED_READ_PATHS"
CONTRACT_POLICY_SOURCE_ENV = "SZZSBJ_WALMART_CLOUD_CONTRACT_POLICY_SOURCE"
# Tencent SCF exports the function's own name; the owner may pin it explicitly instead.
FUNCTION_NAME_ENV = "SZZSBJ_WALMART_FUNCTION_NAME"
_SCF_FUNCTION_NAME_ENV = "SCF_FUNCTIONNAME"
# Cross-instance replay store for writes: a CFS directory mounted into every instance
# (SZZSBJ_WALMART_REPLAY_DIR) or a Redis URL (SZZSBJ_WALMART_REPLAY_REDIS_URL). Without
# either, only the per-instance memory store exists and the executor refuses writes.
REPLAY_DIR_ENV = "SZZSBJ_WALMART_REPLAY_DIR"
REPLAY_REDIS_ENV = "SZZSBJ_WALMART_REPLAY_REDIS_URL"
_MEMORY_REPLAY = MemoryReplayStore()
_REPLAY_CACHE: dict[str, ReplayStore] = {}


def _replay_store_from_env() -> ReplayStore:
    directory = os.environ.get(REPLAY_DIR_ENV, "").strip()
    redis_url = os.environ.get(REPLAY_REDIS_ENV, "").strip()
    if (
        os.environ.get(GENERIC_POLICY_ENV, "legacy").strip() == "restricted-read"
        or security_mode(os.environ) == "protected-contracts"
    ):
        # Reject conflicting configuration instead of silently selecting a backend.
        if directory and redis_url:
            raise ContractError("WALMART_REPLAY_CONFIGURATION_INVALID")
        # Keep restricted-mode cache separate from legacy clients. Never include
        # Redis credentials in cache keys or error messages.
        fingerprint = hashlib.sha256(json.dumps([directory, redis_url]).encode("utf-8")).hexdigest()
        cache_key = f"restricted:{fingerprint}"
        # An in-process backend change must not silently reset the replay window.
        if any(key.startswith("restricted:") and key != cache_key for key in _REPLAY_CACHE):
            raise ContractError("WALMART_REPLAY_CONFIGURATION_CHANGED")
    else:
        cache_key = f"dir={directory}|redis={bool(redis_url)}"
    store = _REPLAY_CACHE.get(cache_key)
    if store is not None:
        return store
    if directory:
        store = FileReplayStore(directory)
    elif redis_url:
        import redis  # optional dependency of the cloud bundle only

        store = RedisReplayStore(redis.Redis.from_url(redis_url, socket_timeout=2.0))
    else:
        store = _MEMORY_REPLAY
    _REPLAY_CACHE[cache_key] = store
    return store


def _function_name_from_env() -> str:
    return (
        os.environ.get(FUNCTION_NAME_ENV, "").strip()
        or os.environ.get(_SCF_FUNCTION_NAME_ENV, "").strip()
    )


def _verifier_from_env(store: str) -> ContractVerifier | None:
    raw = os.environ.get(PUBLIC_KEYS_ENV, "").strip()
    if not raw:
        return None
    return ContractVerifier.from_env_json(
        raw,
        bound_store=store,
        bound_function=_function_name_from_env(),
        replay=_replay_store_from_env(),
    )


def _max_risk_from_env(write_mode: bool) -> str:
    """Per-store ceiling; "write" needs the read-write live mode as well (defense in depth)."""
    value = os.environ.get(MAX_RISK_ENV, "read").strip() or "read"
    if value not in RISK_LEVELS:
        raise ValueError("WALMART_RISK_CEILING_INVALID")
    return "write" if value == "write" and write_mode else "read"


def _contract_policy_source() -> str:
    """Only explicitly selected compatibility runtimes default to packaged contracts."""
    default = "shared" if security_mode(os.environ) == "protected-contracts" else "packaged"
    return os.environ.get(CONTRACT_POLICY_SOURCE_ENV, default).strip()


def _transport_from_env(
    *, store: str, secrets: TencentSsmResolver, signed: bool, write_mode: bool
) -> WalmartHttpsTransport | WalmartDirectReadOnlyTransport:
    """Select exactly one independently approved route; never fall back.

    The old direct-public-readonly mode remains unchanged. Protected direct VPC
    egress requires separate owner approval, V3 and the shared cloud policy.
    """
    mode = os.environ.get(EGRESS_MODE_ENV, "").strip()
    # Shared policy has one owner-approved SCF VPC/NAT/EIP execution route.
    # Alternate egress belongs only to the explicitly configured legacy lanes.
    shared = _contract_policy_source() == "shared"
    if shared and mode != "direct-vpc-protected":
        raise ValueError("WALMART_DIRECT_EGRESS_NOT_APPROVED")
    if mode == "direct-public-readonly":
        if os.environ.get(DIRECT_APPROVED_ENV) != "1" or write_mode:
            raise ValueError("WALMART_DIRECT_WRITE_DENIED")
        return WalmartDirectReadOnlyTransport(
            bound_store=store,
            secret_resolver=secrets,
            timeout=12.0,
            pass_provider_errors=signed,
        )
    if mode == "direct-vpc-protected":
        if (
            not signed
            or security_mode(os.environ) != "protected-contracts"
            or _contract_policy_source() != "shared"
            or os.environ.get(DIRECT_PROTECTED_APPROVED_ENV) != "1"
            or os.environ.get("SZZSBJ_WALMART_PRIVATE_PROXIES", "").strip()
        ):
            raise ValueError("WALMART_DIRECT_EGRESS_NOT_APPROVED")
        # Actual fixed-EIP proof belongs to the owner-approved deployment gate.
        # No caller input may select an egress or supply a destination host.
        return WalmartHttpsTransport(
            proxy_by_store={},
            secret_resolver=secrets,
            timeout=90.0,
            pass_provider_errors=True,
            protected_contracts=True,
            direct_bound_store=store,
        )
    if mode not in ("", "private-proxy"):
        raise ValueError("WALMART_EGRESS_NOT_APPROVED")
    mapping = json.loads(os.environ.get("SZZSBJ_WALMART_PRIVATE_PROXIES", "{}"))
    if not isinstance(mapping, dict) or set(mapping) != {store}:
        raise ValueError("WALMART_EGRESS_MISSING")
    return WalmartHttpsTransport(
        proxy_by_store=mapping,
        secret_resolver=secrets,
        timeout=90.0 if (write_mode or signed) else 12.0,
        pass_provider_errors=write_mode or signed,
        protected_contracts=security_mode(os.environ) == "protected-contracts",
    )


class ReadOnlyStorePolicy:
    def __init__(self, store_code: str, allowed_keys: frozenset[str]) -> None:
        self._store_code = store_code
        self._keys = allowed_keys

    def authorize(
        self,
        *,
        store_code: str,
        operation_key: str,
        is_write: bool,
        approval_ref: str | None,
    ) -> bool:
        return store_code == self._store_code and operation_key in self._keys and not is_write


class StoreWritePolicy:
    """Read keys as before; a write needs its key in the write set *and* an approval_ref."""

    def __init__(
        self, store_code: str, read_keys: frozenset[str], write_keys: frozenset[str]
    ) -> None:
        self._store_code = store_code
        self._read_keys = read_keys
        self._write_keys = write_keys

    def authorize(
        self,
        *,
        store_code: str,
        operation_key: str,
        is_write: bool,
        approval_ref: str | None,
    ) -> bool:
        if store_code != self._store_code:
            return False
        if not is_write:
            return operation_key in self._read_keys
        return (
            operation_key in self._write_keys
            and isinstance(approval_ref, str)
            and 1 <= len(approval_ref) <= 128
        )


def _load_registry(
    approved_keys: frozenset[str],
    approved_write_keys: frozenset[str] = frozenset(),
    *,
    protected_only: bool = False,
) -> ContractRegistry:
    # Snapshot-only OpenAPI loading; arbitrary URLs and remote $ref are forbidden.
    all_write_keys = ALL_WRITE_KEYS if protected_only else LEGACY_WRITE_KEYS
    if approved_write_keys - all_write_keys or approved_keys & all_write_keys:
        raise ValueError("WALMART_WRITE_NOT_AUTHORIZED")
    source = os.environ.get("SZZSBJ_WALMART_CONTRACT_FILE", "")
    if not source:
        combined: list[Operation] = []
        known_keys: set[str] = set()
        for factory in READ_FACTORIES:
            keys = set(factory().keys())
            known_keys |= keys
            combined.extend(factory(approved_keys=approved_keys & keys)._operations.values())
        if approved_keys - known_keys:
            raise ValueError("WALMART_APPROVED_OPERATION_UNKNOWN")
        for factory, _family, keys, _permission in WRITE_FAMILIES:
            if not protected_only and not keys <= LEGACY_WRITE_KEYS:
                continue
            combined.extend(factory(approved_keys=approved_write_keys & keys)._operations.values())
        return ContractRegistry(tuple(combined))
    if approved_write_keys:
        # Writes are only reviewed as built-in contracts; a snapshot cannot enable them.
        raise ValueError("WALMART_WRITE_NOT_AUTHORIZED")
    path = Path(source)
    expected = os.environ.get("SZZSBJ_WALMART_CONTRACT_SHA256", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or not path.is_file():
        raise ValueError("CONTRACT_SNAPSHOT_NOT_APPROVED")
    if path.stat().st_size > MAX_CONTRACT_BYTES:
        raise ValueError("CONTRACT_SNAPSHOT_TOO_LARGE")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("CONTRACT_SNAPSHOT_CHANGED")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("CONTRACT_SNAPSHOT_INVALID")
    return ContractRegistry.from_openapi(parsed, approved_keys=approved_keys)


def _generic_transport_from_env(
    *, store: str, secrets: TencentSsmResolver
) -> WalmartGenericTransport:
    """Reuse the approved network route, not the legacy business risk mode."""
    mode = os.environ.get(EGRESS_MODE_ENV, "").strip()
    if mode == "direct-public-readonly":
        if os.environ.get(DIRECT_APPROVED_ENV) != "1":
            raise ValueError("WALMART_EGRESS_NOT_APPROVED")
        return WalmartGenericTransport(bound_store=store, secret_resolver=secrets)
    if mode not in ("", "private-proxy"):
        raise ValueError("WALMART_EGRESS_NOT_APPROVED")
    mapping = json.loads(os.environ.get("SZZSBJ_WALMART_PRIVATE_PROXIES", "{}"))
    if not isinstance(mapping, dict) or set(mapping) != {store}:
        raise ValueError("WALMART_EGRESS_MISSING")
    return WalmartGenericTransport(bound_store=store, secret_resolver=secrets, proxy=mapping[store])


def _unique_policy_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous JSON instead of silently accepting the last duplicate."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate policy key")
        result[key] = value
    return result


def _restricted_read_policy() -> Callable[[PreparedRequest], None]:
    """Exact cloud-owned path/query-key allowlist; never accept business writes."""
    try:
        encoded = os.environ.get(GENERIC_READ_PATHS_ENV, "")
        if len(encoded.encode("utf-8")) > 65536:
            raise ValueError("policy too large")
        raw = json.loads(encoded, object_pairs_hook=_unique_policy_object)
        if not isinstance(raw, dict) or not raw:
            raise ValueError("empty policy")
        allowed: dict[str, frozenset[str]] = {}
        for path, keys in raw.items():
            if not isinstance(keys, list) or any(
                not isinstance(key, str)
                or not key
                or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in key)
                for key in keys
            ):
                raise ValueError("invalid query keys")
            if len(keys) != len(set(keys)):
                raise ValueError("duplicate query key")
            # Reuse request validation to reject invalid paths and credential-like keys.
            prepare_generic("GET", path, dict.fromkeys(keys, "validation"), None, "json")
            allowed[path] = frozenset(keys)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ContractError("WALMART_GENERIC_POLICY_INVALID") from None

    def authorize(request: PreparedRequest) -> None:
        keys = allowed.get(request.path)
        if (
            request.method != "GET"
            or request.is_write
            or request.body is not None
            or request.response_kind != "json"
            or keys is None
            or not set(request.query).issubset(keys)
        ):
            raise ContractError("WALMART_GENERIC_OPERATION_DENIED")

    return authorize


def _protected_contract_policy(
    *,
    registry: ContractRegistry,
    policy: ReadOnlyStorePolicy | StoreWritePolicy,
    gate: CloudSafetyGate,
) -> Callable[[dict[str, Any], PreparedRequest], None]:
    """Narrow existing signed contracts; never authorize a new operation."""

    def authorize(event: dict[str, Any], request: PreparedRequest) -> None:
        builtin = builtin_for(event["contract"], registry)
        write = request.is_write
        needs_approval = write or request.method != "GET"
        approval = event.get("approval_ref")
        if (
            not builtin.enabled
            or write != builtin.is_write
            or (not write and risk_for(request.method, builtin.key) != "read")
            or (needs_approval and (not isinstance(approval, str) or not approval))
            or not policy.authorize(
                store_code=event["store_code"],
                operation_key=builtin.key,
                is_write=write,
                approval_ref=approval,
            )
        ):
            raise ContractError("WALMART_OWNER_POLICY_DENIED")
        # The independent owner approves the exact signed event, not a caller's
        # arbitrary approval reference. Any change, including a new signature,
        # body, store, request ID or expiry, requires a new independent approval.
        gate.admit(
            event["auth"]["request_id"],
            key_id=event["auth"]["kid"],
            approval_digest=sha256_hex(event) if needs_approval else None,
        )

    return authorize


def _shared_contract_policy(
    *, store: str, gate: CloudSafetyGate
) -> Callable[[dict[str, Any], PreparedRequest], None]:
    """Independent policy for a verified V3 event; no caller-created approval.

    New and revised contracts require the independently published exact shape;
    existing route identity and risk semantics stay pinned.
    """

    def authorize(event: dict[str, Any], request: PreparedRequest) -> None:
        if event["store_code"] != store:
            raise ContractError("WALMART_OWNER_POLICY_DENIED")
        if request.wire is not None:
            public_wire.validate_public_path(request.path)
            public_wire.validate_store_headers(request.wire, request.headers, store, request.query)
        else:
            validate_path(request.path)
        write = request.is_write
        needs_approval = write or request.method != "GET"
        approval = event.get("approval_ref")
        if (
            (request.method == "GET" and (write or request.body is not None))
            or (
                not write and contract_risk(request.method, request.key, request.contract) != "read"
            )
            or (needs_approval and (not isinstance(approval, str) or not approval))
        ):
            raise ContractError("WALMART_OWNER_POLICY_DENIED")
        # Use the verified contract, even when execution re-pins a packaged
        # non-GET to the SCF built-in implementation. No caller-selected group.
        contract = event["contract"]
        try:
            rates = (
                public_wire.selected_rules(contract["wire"], request.query)
                if "wire" in contract
                else public_wire.selected_rate_rules(contract.get("rate_rules"), request.query)
            )
        except public_wire.WireRejected as error:
            raise ContractError("WALMART_CLOUD_CONTRACT_DENIED") from error
        gate.admit(
            event["auth"]["request_id"],
            key_id=event["auth"]["kid"],
            approval_digest=sha256_hex(event) if needs_approval else None,
            contract_scope=shared_contract_scope(store, contract),
            rate_rules=rates,
        )

    return authorize


def main_handler(event: object, context: object) -> dict[str, Any]:
    """Tencent SCF handler; no raw error details, bodies, keys or tokens."""
    mode = security_mode(os.environ)
    if mode == "halted":
        return {"success": False, "status": "WALMART_CLOUD_HALTED"}
    if isinstance(event, dict) and event.get("operation") == "health":
        return {"success": True, "status": "SAFE_RUNTIME_AVAILABLE"}
    live_mode = os.environ.get("SZZSBJ_WALMART_LIVE_MODE")
    if live_mode not in (LIVE_MODE_READ_ONLY, LIVE_MODE_READ_WRITE):
        return {"success": False, "status": "WALMART_LIVE_DISABLED"}
    write_mode = live_mode == LIVE_MODE_READ_WRITE
    store = os.environ.get("SZZSBJ_WALMART_BOUND_STORE", "")
    if not _STORE_PATTERN.fullmatch(store):
        return {"success": False, "status": "WALMART_STORE_BINDING_MISSING"}
    generic = isinstance(event, dict) and event.get("version") == GENERIC_VERSION
    signed = isinstance(event, dict) and event.get("version") == 3
    policy_mode = os.environ.get(GENERIC_POLICY_ENV, "legacy").strip()
    if policy_mode not in ("legacy", "restricted-read"):
        return {"success": False, "status": "WALMART_GENERIC_POLICY_INVALID"}
    restricted = policy_mode == "restricted-read"
    protected = mode == "protected-read"
    protected_contracts = mode == "protected-contracts"
    contract_source = _contract_policy_source()
    if contract_source not in ("packaged", "shared"):
        return {"success": False, "status": "WALMART_CLOUD_POLICY_CONFIG_INVALID"}
    shared_contracts = contract_source == "shared"
    if shared_contracts and (
        not protected_contracts
        or any(
            os.environ.get(name, "").strip()
            for name in (
                "SZZSBJ_WALMART_APPROVED_READ_KEYS",
                "SZZSBJ_WALMART_APPROVED_WRITE_KEYS",
                "SZZSBJ_WALMART_CONTRACT_FILE",
                "SZZSBJ_WALMART_CONTRACT_SHA256",
            )
        )
    ):
        return {"success": False, "status": "WALMART_CLOUD_POLICY_CONFIG_INVALID"}
    if protected_contracts and (not signed or restricted):
        return {"success": False, "status": "WALMART_CLOUD_POLICY_REQUIRED"}
    if protected and not restricted:
        return {"success": False, "status": "WALMART_CLOUD_POLICY_REQUIRED"}
    if restricted and (not generic or write_mode):
        return {"success": False, "status": "WALMART_GENERIC_OPERATION_DENIED"}
    try:
        verifier = _verifier_from_env(store)
        if generic:
            if verifier is None:
                return {"success": False, "status": "WALMART_PROTOCOL_NOT_ENABLED"}
            authorize = None
            if restricted:
                if not verifier.shared_replay:
                    return {"success": False, "status": "WALMART_SHARED_REPLAY_REQUIRED"}
                try:
                    read_policy = _restricted_read_policy()
                    authorize = read_policy
                    if protected:
                        gate = CloudSafetyGate.from_env(os.environ)

                        def protected_authorize(request: PreparedRequest) -> None:
                            read_policy(request)
                            gate.admit(event["auth"]["request_id"], key_id=event["auth"]["kid"])

                        authorize = protected_authorize
                except ContractError as error:
                    return {"success": False, "status": str(error)}
            secrets = TencentSsmResolver(
                TencentApiClient(TemporaryTencentIdentity.from_environment()),
                approved_stores=frozenset({store}),
                version=os.environ.get("SZZSBJ_WALMART_SECRET_VERSION", "v1"),
            )
            return execute_generic_event(
                event,
                verifier=verifier,
                store=store,
                transport=_generic_transport_from_env(store=store, secrets=secrets),
                authorize=authorize,
            )
        if signed and verifier is None:
            return {"success": False, "status": "WALMART_PROTOCOL_NOT_ENABLED"}
        approved = frozenset(
            item.strip()
            for item in os.environ.get("SZZSBJ_WALMART_APPROVED_READ_KEYS", "").split(",")
            if item.strip()
        )
        if not approved and not signed:
            raise ValueError("WALMART_APPROVAL_MISSING")
        approved_write: frozenset[str] = frozenset()
        if write_mode:
            approved_write = frozenset(
                item.strip()
                for item in os.environ.get("SZZSBJ_WALMART_APPROVED_WRITE_KEYS", "").split(",")
                if item.strip()
            )
        # v3 rebuilds the operation from the signed contract; the legacy registry is only
        # needed for v1/v2 events.
        if protected_contracts:
            if verifier is None or not verifier.shared_replay:
                return {"success": False, "status": "WALMART_SHARED_REPLAY_REQUIRED"}
            if os.environ.get("SZZSBJ_WALMART_CONTRACT_FILE"):
                return {"success": False, "status": "WALMART_CLOUD_POLICY_REQUIRED"}
            registry = (
                ContractRegistry(())
                if shared_contracts
                else _load_registry(approved, approved_write, protected_only=True)
            )
        else:
            registry = ContractRegistry(()) if signed else _load_registry(approved, approved_write)
        secrets = TencentSsmResolver(
            TencentApiClient(TemporaryTencentIdentity.from_environment()),
            approved_stores=frozenset({store}),
            version=os.environ.get("SZZSBJ_WALMART_SECRET_VERSION", "v1"),
        )
        transport = _transport_from_env(
            store=store, secrets=secrets, signed=signed, write_mode=write_mode
        )
        policy: ReadOnlyStorePolicy | StoreWritePolicy
        if write_mode:
            policy = StoreWritePolicy(store, approved, approved_write)
        else:
            policy = ReadOnlyStorePolicy(store, approved)
        authorize_signed = None
        if protected_contracts:
            gate = CloudSafetyGate.from_env(os.environ)
            if shared_contracts:
                authorize_signed = _shared_contract_policy(store=store, gate=gate)
            else:
                authorize_signed = _protected_contract_policy(
                    registry=registry, policy=policy, gate=gate
                )
        executor = WalmartCloudExecutor(
            registry=registry,
            store_allowlist=frozenset({store}),
            policy=policy,
            transport=transport,
            verifier=verifier,
            max_risk=_max_risk_from_env(write_mode),
            authorize_signed=authorize_signed,
            shared_contract_policy=shared_contracts,
        )
        return executor.handle(event)
    except Exception:
        return {"success": False, "status": "WALMART_RUNTIME_UNAVAILABLE"}
