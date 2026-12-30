"""Fail-closed per-store SCF entrypoint for approved Walmart operations.

Owner must deploy *one bound function and restricted role per store*. This
module does not grant access to SSM, install a proxy, or enable live mode.
New executors default to signed V3 and shared policy. Public keys, shared replay,
store-bound credentials, independently approved VPC egress and live mode are
still required. Writes additionally require a write ceiling and independent approval.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from typing import Any

from app.integrations.walmart import public_wire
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
)
from app.integrations.walmart.contracts import (
    ContractError,
    PreparedRequest,
    sha256_hex,
)
from app.integrations.walmart.https_transport import WalmartHttpsTransport
from app.integrations.walmart.marketplace_path import validate_path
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


def _validate_store_redis(store: str) -> None:
    from urllib.parse import urlsplit

    invalid = ContractError("WALMART_REPLAY_CONFIGURATION_INVALID")
    if (
        os.environ.get(REPLAY_DIR_ENV)
        or os.environ.get("SZZSBJ_WALMART_FILE_STAGE_APPROVED") != "1"
    ):
        raise invalid
    targets = {}
    for role, name in (
        ("gate", "SZZSBJ_WALMART_CLOUD_SECURITY_REDIS_URL"),
        ("replay", REPLAY_REDIS_ENV),
        ("files", "SZZSBJ_WALMART_FILE_STAGE_REDIS_URL"),
    ):
        value = os.environ.get(name, "")
        url = urlsplit(value)
        if (
            url.scheme != "rediss"
            or not value.startswith("rediss://")
            or not url.hostname
            or not url.port
            or not url.password
            or url.username != f"wmt-{store.lower()}-{role}"
            or url.query
            or url.fragment
            or url.path not in ("", "/", "/0")
        ):
            raise invalid
        targets[role] = (url.hostname, url.port)
    if targets["gate"] != targets["replay"] or targets["gate"] == targets["files"]:
        raise invalid


def _replay_store_from_env() -> ReplayStore:
    directory = os.environ.get(REPLAY_DIR_ENV, "").strip()
    redis_url = os.environ.get(REPLAY_REDIS_ENV, "").strip()
    if directory and redis_url:
        raise ContractError("WALMART_REPLAY_CONFIGURATION_INVALID")
    cache_key = hashlib.sha256(
        json.dumps(
            [
                directory,
                redis_url,
                os.environ.get("SZZSBJ_WALMART_STORE_REPLAY"),
                os.environ.get("SZZSBJ_WALMART_BOUND_STORE"),
            ]
        ).encode()
    ).hexdigest()
    if any(key != cache_key for key in _REPLAY_CACHE):
        raise ContractError("WALMART_REPLAY_CONFIGURATION_CHANGED")
    store = _REPLAY_CACHE.get(cache_key)
    if store is not None:
        return store
    if directory:
        store = FileReplayStore(directory)
    elif redis_url:
        import redis  # optional dependency of the cloud bundle only

        options = {}
        prefix = "szzsbj:walmart:replay:"
        if os.environ.get("SZZSBJ_WALMART_STORE_REPLAY") == "1":
            options = {"ssl_check_hostname": True, "ssl_cert_reqs": "required"}
            prefix += os.environ["SZZSBJ_WALMART_BOUND_STORE"] + ":"
        store = RedisReplayStore(
            redis.Redis.from_url(redis_url, socket_timeout=2.0, **options), prefix=prefix
        )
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
) -> WalmartHttpsTransport:
    mode = os.environ.get(EGRESS_MODE_ENV, "").strip()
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
            secret_resolver=secrets,
            timeout=90.0,
            pass_provider_errors=True,
            direct_bound_store=store,
        )
    raise ValueError("WALMART_DIRECT_EGRESS_NOT_APPROVED")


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
        needs_approval = (
            write
            or request.method != "GET"
            or (
                event.get("actor") == {"kind": "system", "uid": "enrollment"}
                and request.key == "wfs_inventory"
            )
        )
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


class _BoundSeller:
    """Use the very same SSM credential that is exchanged for the access token."""

    def __init__(self, resolver, gate, required):
        self.resolver, self.gate, self.required = resolver, gate, required
        self.verified = None

    def get_store_credentials(self, store_code):
        pin = self.gate.seller_pin(store_code)
        credential = self.resolver.get_store_credentials(store_code)
        actual = hashlib.sha256(credential.client_id.encode()).hexdigest()
        if pin is not None or self.required:
            if pin != actual.encode() or not re.fullmatch(r"[!-9;-~]+", credential.client_id):
                raise ContractError("WALMART_SELLER_MISMATCH")
            self.verified = actual
        return credential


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
    if (
        mode != "protected-contracts"
        or _contract_policy_source() != "shared"
        or not isinstance(event, dict)
        or type(event.get("version")) is not int
        or event["version"] != 3
    ):
        return {"success": False, "status": "WALMART_CLOUD_POLICY_REQUIRED"}
    if any(
        os.environ.get(name, "").strip()
        for name in (
            "SZZSBJ_WALMART_APPROVED_READ_KEYS",
            "SZZSBJ_WALMART_APPROVED_WRITE_KEYS",
            "SZZSBJ_WALMART_CONTRACT_FILE",
            "SZZSBJ_WALMART_CONTRACT_SHA256",
        )
    ):
        return {"success": False, "status": "WALMART_CLOUD_POLICY_CONFIG_INVALID"}
    try:
        if os.environ.get("SZZSBJ_WALMART_STORE_REPLAY") == "1":
            _validate_store_redis(store)
        verifier = _verifier_from_env(store)
        if verifier is None:
            return {"success": False, "status": "WALMART_PROTOCOL_NOT_ENABLED"}
        if not verifier.shared_replay:
            return {"success": False, "status": "WALMART_SHARED_REPLAY_REQUIRED"}
        secrets = TencentSsmResolver(
            TencentApiClient(TemporaryTencentIdentity.from_environment()),
            approved_stores=frozenset({store}),
            version=os.environ.get("SZZSBJ_WALMART_SECRET_VERSION", "v1"),
        )
        gate = CloudSafetyGate.from_env(os.environ)
        probe = (
            event.get("actor") == {"kind": "system", "uid": "enrollment"}
            and event.get("contract", {}).get("key") == "wfs_inventory"
        )
        scoped = os.environ.get("SZZSBJ_WALMART_STORE_REPLAY") == "1"
        if probe and not scoped:
            raise ContractError("WALMART_SELLER_BINDING_REQUIRED")
        ceiling = _max_risk_from_env(write_mode)
        if probe and ceiling != "write":
            raise ContractError("WALMART_ENROLLMENT_WRITE_REQUIRED")
        bound = _BoundSeller(secrets, gate, probe or scoped)
        transport = _transport_from_env(
            store=store, secrets=bound, signed=True, write_mode=write_mode
        )
        authorize_signed = _shared_contract_policy(store=store, gate=gate)
        executor = WalmartCloudExecutor(
            store_allowlist=frozenset({store}),
            transport=transport,
            verifier=verifier,
            max_risk=ceiling,
            authorize_signed=authorize_signed,
            shared_contract_policy=True,
        )
        reply = executor.handle(event)
        if (
            reply.get("success") is True
            and reply.get("api_key") == "wfs_inventory"
            and event.get("actor") == {"kind": "system", "uid": "enrollment"}
        ):
            version = (
                context.get("function_version")
                if isinstance(context, dict)
                else getattr(context, "function_version", None)
            )
            if re.fullmatch("[1-9][0-9]*", str(version)):
                reply["executor_version"] = str(version)
                if probe and bound.verified:
                    from app.integrations.walmart import file_stage

                    rid = event["auth"]["request_id"]
                    file_stage.probe_upload(store, rid, executor=True)
                    reply["stage_proof"] = file_stage.write_response(
                        store, rid, [store, rid, ceiling]
                    )
                    reply["seller_client_sha256"] = bound.verified
                    reply["probe_id"] = event["auth"]["request_id"]
        return reply
    except Exception:
        return {"success": False, "status": "WALMART_RUNTIME_UNAVAILABLE"}
