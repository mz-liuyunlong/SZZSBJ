"""Owner-managed SCF cloud-side Walmart request executor.

The API registry, store scope, and owner decision are checked again inside the
protected execution boundary. The main-server envelope is NEVER trusted.
Live transports and approval policies must be injected by the security owner.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol
from urllib.parse import unquote

from app.integrations.walmart import file_stage, public_wire
from app.integrations.walmart.cloud_contracts import builtin_for, builtin_non_get_registry
from app.integrations.walmart.contract_signing import RISK_WRITE, ContractVerifier
from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    Operation,
    PreparedRequest,
)
from app.integrations.walmart.generic_protocol import validate_path
from app.integrations.walmart.https_transport import TransportRejected
from app.integrations.walmart.operations_catalog import PROTECTED_WRITE_KEYS
from app.integrations.walmart.scf_bridge import _contains_secret_key

RISK_LEVELS = ("read", "write")


class CallPolicy(Protocol):
    def authorize(
        self,
        *,
        store_code: str,
        operation_key: str,
        is_write: bool,
        approval_ref: str | None,
    ) -> bool: ...


class CloudTransport(Protocol):
    def execute(self, *, store_code: str, request: Any) -> tuple[Any, ...]: ...


MAX_RESULT_BYTES_V1 = 1024 * 1024
# Tencent SCF caps a synchronous response at 6 MB; leave headroom for the envelope.
MAX_RESULT_BYTES_V2 = 5 * 1024 * 1024 + 512 * 1024


def _packaged_route(registry: ContractRegistry, request: PreparedRequest) -> bool:
    """Reject aliases; a reviewed revision of the same operation is not an alias."""
    for key in registry.keys():
        if key == request.key:
            continue
        operation = registry.get(key)
        if operation.method != request.method:
            continue
        pattern = re.sub(r"\\\{[A-Za-z][A-Za-z0-9_]*\\\}", "[^/]+", re.escape(operation.path))
        if re.fullmatch(pattern, unquote(request.path), flags=re.IGNORECASE):
            return True
    return False


def _reviewable_revision(operation: Operation, previous: Operation | None, *, risk: str) -> bool:
    """Full independent policy and exact approval still required for every revision."""
    if (
        not operation.family
        or not operation.permission
        or not operation.source
        or operation.source == "unverified"
        or not operation.media_supported
        or operation.request_content_type != "application/json"
        or operation.response_kind != "json"
        or (operation.has_body and operation.request_schema is None)
    ):
        return False
    if previous is None:
        # Unknown non-GET operations never become a new read-semantic exception.
        return operation.is_write and risk == RISK_WRITE
    if (
        operation.method != previous.method
        or operation.path != previous.path
        or operation.is_write != previous.is_write
        or operation.request_content_type != previous.request_content_type
        or operation.response_kind != previous.response_kind
    ):
        # A different operation identity, risk or media needs separate review.
        return False
    if operation.is_write:
        return risk == RISK_WRITE
    # Keep the existing reviewed POST route and read classification. Even a new
    # owner-approved schema may not open an unrestricted body under the read ceiling.
    schema = operation.request_schema
    return (
        risk == "read"
        and operation.method == "POST"
        and operation.has_body
        and schema is not None
        and schema.get("type") == "object"
        and schema.get("additionalProperties") is False
    )


class WalmartCloudExecutor:
    """Runtime executor; never serialize credentials, tokens or raw exceptions.

    Event protocol v1: read-only contract (non-2xx is an error, JSON only).
    Event protocol v2: adds ``accept`` ("json" | "pdf"); a provider 4xx/5xx comes back as
    ``success=True`` with ``provider_error`` so the caller can show Walmart's reason.
    Event protocol v3: the event carries the signed contract itself. The executor verifies
    the signature (``verifier``), rebuilds the operation from the contract, re-validates
    the request with the same contract code, and applies a per-store risk ceiling
    (``max_risk``: "read" rejects every mutating contract) instead of per-key allowlists.
    """

    def __init__(
        self,
        *,
        registry: ContractRegistry,
        store_allowlist: frozenset[str],
        policy: CallPolicy,
        transport: CloudTransport,
        verifier: ContractVerifier | None = None,
        max_risk: str = "read",
        builtin_non_get: ContractRegistry | None = None,
        authorize_signed: Callable[[dict[str, Any], PreparedRequest], None] | None = None,
        shared_contract_policy: bool = False,
    ) -> None:
        if max_risk not in RISK_LEVELS:
            raise ContractError("WALMART_RISK_CEILING_INVALID")
        # Non-GET v3 calls must equal this package's own contracts (None = the built-in set).
        self._builtin_non_get = builtin_non_get
        if shared_contract_policy and (
            authorize_signed is None or verifier is None or not verifier.shared_replay
        ):
            raise ContractError("WALMART_CLOUD_POLICY_REQUIRED")
        self._shared_contract_policy = shared_contract_policy
        self._registry = registry
        self._stores = store_allowlist
        self._policy = policy
        self._transport = transport
        self._verifier = verifier
        self._max_risk = max_risk
        self._authorize_signed = authorize_signed

    def handle(self, event: object) -> dict[str, Any]:
        try:
            return self._handle_approved(event)
        except (
            ContractError,
            TransportRejected,
            public_wire.WireRejected,
            file_stage.StageRejected,
        ) as error:
            return {"success": False, "status": str(error)}
        except Exception:
            return {"success": False, "status": "WALMART_EXECUTOR_FAILURE"}

    def _handle_approved(self, event: object) -> dict[str, Any]:
        if not isinstance(event, dict):
            raise ContractError("WALMART_EVENT_INVALID")
        if event.get("version") == 3:
            if len(public_wire.json_bytes(event)) > public_wire.INLINE_EVENT_MAX:
                raise ContractError("WALMART_REQUEST_TOO_LARGE")
            return self._handle_signed(event)
        if self._shared_contract_policy:
            raise ContractError("WALMART_CLOUD_POLICY_REQUIRED")
        allowed_fields = {
            "version",
            "operation",
            "store_code",
            "api_key",
            "method",
            "path",
            "query",
            "body",
            "approval_ref",
            "accept",
        }
        version = event.get("version")
        if set(event) - allowed_fields or version not in (1, 2):
            raise ContractError("WALMART_EVENT_INVALID")
        accept = event.get("accept", "json")
        if version == 1 and "accept" in event:
            raise ContractError("WALMART_EVENT_INVALID")
        if accept not in ("json", "pdf", "zip"):
            raise ContractError("WALMART_EVENT_INVALID")
        if event.get("operation") != "marketplace_call":
            raise ContractError("WALMART_EVENT_INVALID")
        if event.get("method") != "GET":
            # Legacy v1 / v2 events are read-only: POST / PUT / PATCH / DELETE are refused
            # here, before the contract is prepared and before any token or request. Writes
            # and read-semantic POSTs only run through signed v3 contracts, which the cloud
            # pins to its own built-in contracts (cloud_contracts).
            raise ContractError("WALMART_LEGACY_READ_ONLY")
        store = event.get("store_code")
        key = event.get("api_key")
        if not isinstance(store, str) or store not in self._stores:
            raise ContractError("WALMART_STORE_NOT_AUTHORIZED")
        if not isinstance(key, str):
            raise ContractError("WALMART_API_NOT_REGISTERED")
        approval = event.get("approval_ref")
        if approval is not None and (
            not isinstance(approval, str) or not 1 <= len(approval) <= 128
        ):
            raise ContractError("WALMART_APPROVAL_INVALID")
        request = self._registry.prepare(
            key, params=event.get("query"), body=event.get("body"), allow_writes=True
        )
        if request.method != event.get("method") or request.path != event.get("path"):
            raise ContractError("WALMART_OPERATION_MISMATCH")
        if accept != getattr(request, "response_kind", "json"):
            raise ContractError("WALMART_OPERATION_MISMATCH")
        if request.is_write and not approval:
            raise ContractError("WALMART_WRITE_APPROVAL_REQUIRED")
        if not self._policy.authorize(
            store_code=store,
            operation_key=key,
            is_write=request.is_write,
            approval_ref=approval,
        ):
            raise ContractError("WALMART_OWNER_POLICY_DENIED")
        status, data = self._transport.execute(store_code=store, request=request)
        if type(status) is not int or not 100 <= status <= 599:
            raise ContractError("WALMART_PROVIDER_ERROR")
        provider_ok = 200 <= status < 300
        if not provider_ok and version == 1:
            raise ContractError("WALMART_PROVIDER_ERROR")
        if _contains_secret_key(data):
            raise ContractError("WALMART_PROVIDER_SENSITIVE_RESPONSE")
        try:
            serialized = json.dumps(data, separators=(",", ":"))
        except (TypeError, ValueError):
            raise ContractError("WALMART_PROVIDER_RESPONSE_INVALID") from None
        limit = MAX_RESULT_BYTES_V2 if version == 2 else MAX_RESULT_BYTES_V1
        if len(serialized.encode("utf-8")) > limit:
            raise ContractError("WALMART_PROVIDER_RESPONSE_TOO_LARGE")
        if not provider_ok:
            return {
                "success": True,
                "status_code": status,
                "store_code": store,
                "api_key": key,
                "data": None,
                "provider_error": data,
            }
        return {
            "success": True,
            "status_code": status,
            "store_code": store,
            "api_key": key,
            "data": data,
        }

    # ----- protocol v3 -------------------------------------------------------------

    def _handle_signed(self, event: dict[str, Any]) -> dict[str, Any]:
        allowed_fields = {
            "version",
            "operation",
            "store_code",
            "function_name",
            "contract",
            "method",
            "path",
            "params",
            "body",
            "accept",
            "risk",
            "approval_ref",
            "actor",
            "auth",
        }
        if set(event) - allowed_fields or event.get("operation") != "marketplace_call":
            raise ContractError("WALMART_EVENT_INVALID")
        if self._verifier is None:
            raise ContractError("WALMART_PROTOCOL_NOT_ENABLED")
        store = event.get("store_code")
        if not isinstance(store, str) or store not in self._stores:
            raise ContractError("WALMART_STORE_NOT_AUTHORIZED")
        # Actor shape is validated (and signed) inside the verifier.
        accept = event.get("accept", "json")
        if accept not in public_wire.RESPONSE_KINDS:
            raise ContractError("WALMART_EVENT_INVALID")
        # Signature, key, freshness, replay, store/function binding, contract shape,
        # hashes and the method-derived risk level.
        verified = self._verifier.verify(event)
        operation = verified.operation
        if operation.key in PROTECTED_WRITE_KEYS and self._authorize_signed is None:
            raise ContractError("WALMART_CLOUD_POLICY_REQUIRED")
        wire = operation.wire
        generic = wire is not None
        if generic and (
            not self._shared_contract_policy
            or not operation.family
            or not operation.permission
            or not operation.source
            or operation.source == "unverified"
            or operation.is_write != (verified.risk == RISK_WRITE)
        ):
            raise ContractError("WALMART_CLOUD_POLICY_REQUIRED")
        revised = False
        if not generic and (operation.method != "GET" or event.get("method") != "GET"):
            if verified.risk != RISK_WRITE or self._max_risk == "write":
                packaged = self._builtin_non_get or builtin_non_get_registry()
                try:
                    operation = builtin_for(event.get("contract"), packaged)
                except ContractError:
                    previous = (
                        packaged.get(operation.key) if operation.key in packaged.keys() else None
                    )
                    if not self._shared_contract_policy or not _reviewable_revision(
                        operation, previous, risk=verified.risk
                    ):
                        raise
                    # The independent policy pins the complete revised contract; the
                    # exact event must also be approved before transport.
                    revised = True
        dynamic_write = revised and operation.is_write
        if self._shared_contract_policy and not generic and operation.method == "GET":
            packaged = self._builtin_non_get or builtin_non_get_registry()
            if operation.key in packaged.keys():
                raise ContractError("WALMART_CONTRACT_MISMATCH")
        registry = ContractRegistry((operation,))
        # Same contract code as the server: path/query values are re-validated against the
        # field schemas and the resolved path must equal what the caller claims to call.
        body = file_stage.read_event_body(event, wire, role="executor")
        request = registry.prepare(
            operation.key, params=event.get("params"), body=body, allow_writes=True
        )
        if request.method != event.get("method") or request.path != event.get("path"):
            raise ContractError("WALMART_OPERATION_MISMATCH")
        if accept != request.response_kind:
            raise ContractError("WALMART_OPERATION_MISMATCH")
        if wire is not None:
            public_wire.validate_public_path(request.path)
            public_wire.validate_store_headers(wire, request.headers, store)
        if revised:
            validate_path(request.path)
            if _packaged_route(self._builtin_non_get or builtin_non_get_registry(), request):
                raise ContractError("WALMART_CONTRACT_MISMATCH")
        approval = event.get("approval_ref")
        # Risk comes from the verifier (method-based, reviewer requirement 3), never from
        # the contract's own ``mutating`` flag alone.
        if verified.risk == RISK_WRITE or request.is_write:
            if self._max_risk != "write":
                raise ContractError("WALMART_RISK_CEILING_DENIED")
            if not approval:
                raise ContractError("WALMART_WRITE_APPROVAL_REQUIRED")
            if not self._verifier.shared_replay:
                # A write may only run where a replayed request is refused by every
                # instance of this function, not just by the one that saw it first.
                raise ContractError("WALMART_REPLAY_STORE_REQUIRED")
        if self._authorize_signed is not None:
            self._authorize_signed(event, request)
        transport_result = self._transport.execute(store_code=store, request=request)
        if not isinstance(transport_result, tuple) or len(transport_result) not in (2, 3):
            raise ContractError("WALMART_PROVIDER_RESPONSE_INVALID")
        status, data = transport_result[:2]
        headers: dict[str, str] = {}
        if len(transport_result) == 3:
            raw_headers = transport_result[2]
            if not isinstance(raw_headers, Mapping):
                raise ContractError("WALMART_PROVIDER_RESPONSE_INVALID")
            headers = public_wire.response_headers({}, raw_headers)
        content_type = "application/json"
        if wire is not None:
            if not isinstance(data, public_wire.WireResult) or data.status != status:
                raise ContractError("WALMART_PROVIDER_RESPONSE_INVALID")
            headers = public_wire.response_headers(wire, data.headers)
            content_type, data = data.content_type, data.data
        if type(status) is not int or not 100 <= status <= 599:
            raise ContractError("WALMART_PROVIDER_ERROR")
        if _contains_secret_key(data):
            raise ContractError("WALMART_PROVIDER_SENSITIVE_RESPONSE")
        try:
            serialized = json.dumps(data, separators=(",", ":"))
        except (TypeError, ValueError):
            raise ContractError("WALMART_PROVIDER_RESPONSE_INVALID") from None
        staged = file_stage.staged_profile(wire)
        if not staged and len(serialized.encode("utf-8")) > MAX_RESULT_BYTES_V2:
            raise ContractError("WALMART_PROVIDER_RESPONSE_TOO_LARGE")
        provider_ok = 200 <= status < 300
        if wire is not None and operation.is_write:
            if not provider_ok:
                data = {"code": "WALMART_PROVIDER_ERROR"}
            elif not wire.get("return_write_response", False):
                data = {"accepted": True}
        if not generic and (dynamic_write or operation.key in PROTECTED_WRITE_KEYS):
            if not provider_ok:
                data = {"code": "WALMART_PROVIDER_ERROR"}
            elif dynamic_write or operation.key == "webhook_subscription_status_update":
                # Walmart may return subscription authentication settings. Never return
                # the raw body. This is an HTTP acknowledgement, not a state read-back.
                data = {"accepted": True, "verification_required": True}
        if staged and provider_ok and data is not None:
            data = file_stage.write_response(store, verified.request_id, data)
        return {
            "success": True,
            "protocol": 3,
            "status_code": status,
            "store_code": store,
            "api_key": operation.key,
            "request_id": verified.request_id,
            "risk": verified.risk,
            "contract_sha256": verified.contract_sha256,
            "registry_version": str(event["contract"].get("registry_version", "")),
            "data": data if provider_ok else None,
            "provider_error": None if provider_ok else data,
            "headers": headers,
            **(
                {
                    "content_type": content_type,
                    "verification_required": operation.is_write and provider_ok,
                }
                if generic
                else {}
            ),
        }
