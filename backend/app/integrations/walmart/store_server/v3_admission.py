"""Offline candidate for a V3-authorized, store-bound SSH execution route.

The independent broker and child alone hold a distinct per-store Fernet key.
The main server may relay an opaque grant, never the provider bearer token.
No live entrypoint, provisioning or fallback is enabled by this module.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.integrations.walmart.cloud_executor import MAX_RESULT_BYTES_V2, WalmartCloudExecutor
from app.integrations.walmart.cloud_safety import CloudSafetyGate
from app.integrations.walmart.contract_signing import ContractVerifier, ReplayStore
from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    PreparedRequest,
    canonical_json,
    operation_from_contract,
    sha256_hex,
)
from app.integrations.walmart.scf_bridge import _contains_secret_key
from app.integrations.walmart.store_server import child_read_exec, store_exec

GRANT_TTL = 30
MAX_GRANT_BYTES = 16384
_STORE = re.compile(r"(?:HK|CN)[0-9]{4}")
_REQUEST_ID = re.compile(r"[a-f0-9]{32}")
SUPPORTED_OPERATIONS = frozenset(store_exec.OPERATIONS) | child_read_exec.OPERATIONS


def _deny(code: str) -> dict[str, Any]:
    return {"success": False, "status": code}


def _event_binding(event: Mapping[str, Any], store: str) -> tuple[str, int, str]:
    if (
        type(event.get("version")) is not int
        or event["version"] != 3
        or event.get("operation") != "marketplace_call"
        or event.get("store_code") != store
        or len(canonical_json(dict(event))) > store_exec.MAX_INPUT
    ):
        raise ContractError("WALMART_CHILD_EVENT_INVALID")
    auth = event.get("auth")
    if not isinstance(auth, dict):
        raise ContractError("WALMART_CHILD_EVENT_INVALID")
    request_id, expires = auth.get("request_id"), auth.get("expires_at")
    if (
        not isinstance(request_id, str)
        or not _REQUEST_ID.fullmatch(request_id)
        or type(expires) is not int
    ):
        raise ContractError("WALMART_CHILD_EVENT_INVALID")
    return request_id, expires, sha256_hex(dict(event))


class _DenyLegacy:
    def authorize(self, **kwargs: Any) -> bool:
        return False


class _GrantTransport:
    """Internal transport used only after the existing independent V3 admission."""

    def __init__(
        self,
        event: dict[str, Any],
        store: str,
        cipher: Fernet,
        token_provider: Callable[[str], tuple[str, int]],
        clock: Callable[[], float],
    ) -> None:
        self.event = event
        self.store = store
        self.cipher = cipher
        self.token_provider = token_provider
        self.clock = clock
        self.grant: str | None = None

    def execute(self, *, store_code: str, request: PreparedRequest) -> tuple[int, Any]:
        if store_code != self.store or request.key not in SUPPORTED_OPERATIONS:
            raise ContractError("WALMART_CHILD_OPERATION_DENIED")
        # Refuse incompatible business shapes before acquiring a real bearer.
        _validate_wire("validation-only", _wire_request(self.store, request), self.store)
        request_id, event_expiry, digest = _event_binding(self.event, self.store)
        started = int(self.clock())
        if started >= event_expiry:
            raise ContractError("WALMART_CHILD_GRANT_EXPIRED")
        token, lifetime = self.token_provider(self.store)
        now = int(self.clock())
        if (
            not isinstance(token, str)
            or not 1 <= len(token) <= 8192
            or any(c.isspace() for c in token)
            or type(lifetime) is not int
            or not 1 <= lifetime <= 900
        ):
            raise ContractError("WALMART_CHILD_TOKEN_UNAVAILABLE")
        expires = min(event_expiry, started + lifetime - 5, now + GRANT_TTL)
        if expires <= now:
            raise ContractError("WALMART_CHILD_GRANT_EXPIRED")
        grant = {
            "version": 1,
            "store_code": self.store,
            "request_id": request_id,
            "event_sha256": digest,
            "expires_at": expires,
            "bearer": token,
        }
        self.grant = self.cipher.encrypt_at_time(canonical_json(grant), now).decode("ascii")
        if len(self.grant) > MAX_GRANT_BYTES:
            raise ContractError("WALMART_CHILD_GRANT_INVALID")
        return 200, {"admitted": True}


class ChildGrantBroker:
    """Trusted broker composition: the main caller cannot supply an approval policy."""

    def __init__(
        self,
        *,
        store: str,
        verifier: ContractVerifier,
        gate: CloudSafetyGate,
        cipher: Fernet,
        token_provider: Callable[[str], tuple[str, int]],
        max_risk: str = "read",
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not _STORE.fullmatch(store) or not verifier.shared_replay:
            raise ContractError("WALMART_CHILD_BROKER_CONFIG_INVALID")
        self._store = store
        self._verifier = verifier
        self._gate = gate
        self._cipher = cipher
        self._token = token_provider
        self._risk = max_risk
        self._clock = clock

    def invoke(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        from app.integrations.walmart.scf_runtime import _shared_contract_policy

        try:
            event = json.loads(canonical_json(dict(payload)))
            request_id, _, digest = _event_binding(event, self._store)
            transport = _GrantTransport(event, self._store, self._cipher, self._token, self._clock)
            executor = WalmartCloudExecutor(
                registry=ContractRegistry(()),
                store_allowlist=frozenset({self._store}),
                policy=_DenyLegacy(),
                transport=transport,
                verifier=self._verifier,
                max_risk=self._risk,
                authorize_signed=_shared_contract_policy(store=self._store, gate=self._gate),
                shared_contract_policy=True,
            )
            result = executor.handle(event)
            if result.get("success") is not True or not transport.grant:
                return _deny("WALMART_CHILD_ADMISSION_DENIED")
            return {
                "success": True,
                "store_code": self._store,
                "request_id": request_id,
                "event_sha256": digest,
                "grant": transport.grant,
            }
        except Exception:
            return _deny("WALMART_CHILD_ADMISSION_DENIED")


def _prepare(event: Mapping[str, Any]) -> PreparedRequest:
    operation = operation_from_contract(event["contract"])
    if operation.key not in SUPPORTED_OPERATIONS:
        raise ContractError("WALMART_CHILD_OPERATION_DENIED")
    request = ContractRegistry((operation,)).prepare(
        operation.key,
        params=event.get("params"),
        body=event.get("body"),
        allow_writes=True,
    )
    if (
        request.method != event.get("method")
        or request.path != event.get("path")
        or request.response_kind != event.get("accept")
    ):
        raise ContractError("WALMART_CHILD_EVENT_INVALID")
    return request


def _wire_request(store: str, request: PreparedRequest) -> dict[str, Any]:
    return {
        "v": 1,
        "store": store,
        "key": request.key,
        "method": request.method,
        "path": request.path,
        "query": dict(request.query),
        "body": request.body,
        "response_kind": request.response_kind,
    }


def _validate_wire(token: str, request: dict[str, Any], store: str) -> None:
    if request.get("key") in child_read_exec.OPERATIONS:
        child_read_exec.validate(token, request, store)
    else:
        store_exec._validate(token, request, store)


def _execute_wire(token: str, request: dict[str, Any], store: str) -> dict[str, Any]:
    if request.get("key") in child_read_exec.OPERATIONS:
        return child_read_exec.execute(token, request, store)
    return store_exec.execute(token, request, store)


def _provider_data(reply: Mapping[str, Any], request: PreparedRequest) -> Any:
    data = reply.get("json")
    status = reply.get("status")
    if type(status) is not int or not 100 <= status <= 599 or reply.get("error"):
        raise ContractError("WALMART_CHILD_RESULT_UNKNOWN")
    if 200 <= status < 300:
        if request.response_kind == "pdf":
            data = {"content_type": "application/pdf", "data_base64": reply.get("pdf_b64")}
        elif request.response_kind == "zip":
            data = {
                "content_type": "application/zip",
                "data_base64": reply.get("zip_b64"),
                "request_id": request.query.get("requestId"),
            }
    if _contains_secret_key(data):
        raise ContractError("WALMART_CHILD_RESULT_UNKNOWN")
    if len(canonical_json(data)) > MAX_RESULT_BYTES_V2:
        raise ContractError("WALMART_CHILD_RESULT_UNKNOWN")
    return data


class ChildExecutor:
    """Owner-installed single-store worker; use a separate durable replay directory."""

    def __init__(
        self,
        *,
        store: str,
        cipher: Fernet,
        replay: ReplayStore,
        execute: Callable[..., dict[str, Any]] = _execute_wire,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not _STORE.fullmatch(store) or not replay.shared:
            raise ContractError("WALMART_CHILD_CONFIG_INVALID")
        self._store = store
        self._cipher = cipher
        self._replay = replay
        self._execute = execute
        self._clock = clock

    def invoke(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        try:
            if set(payload) != {"event", "grant"}:
                raise ContractError("WALMART_CHILD_GRANT_INVALID")
            event, sealed = payload["event"], payload["grant"]
            if not isinstance(event, dict) or not isinstance(sealed, str):
                raise ContractError("WALMART_CHILD_GRANT_INVALID")
            if not 1 <= len(sealed) <= MAX_GRANT_BYTES:
                raise ContractError("WALMART_CHILD_GRANT_INVALID")
            request_id, event_expiry, digest = _event_binding(event, self._store)
            now = int(self._clock())
            raw = self._cipher.decrypt_at_time(sealed.encode("ascii"), GRANT_TTL, now)
            grant = json.loads(raw)
            if not isinstance(grant, dict) or set(grant) != {
                "version",
                "store_code",
                "request_id",
                "event_sha256",
                "expires_at",
                "bearer",
            }:
                raise ContractError("WALMART_CHILD_GRANT_INVALID")
            expires, token = grant["expires_at"], grant["bearer"]
            if (
                type(grant["version"]) is not int
                or grant["version"] != 1
                or grant["store_code"] != self._store
                or grant["request_id"] != request_id
                or grant["event_sha256"] != digest
                or type(expires) is not int
                or not now < expires <= min(event_expiry, now + GRANT_TTL)
                or not isinstance(token, str)
                or not 1 <= len(token) <= 8192
                or any(c.isspace() for c in token)
            ):
                raise ContractError("WALMART_CHILD_GRANT_INVALID")
            request = _prepare(event)
            wire = _wire_request(self._store, request)
            # The old executor's operation-specific shape checks remain mandatory.
            _validate_wire(token, wire, self._store)
            if not self._replay.claim("child-grant", request_id, expires, now):
                raise ContractError("WALMART_CHILD_GRANT_REPLAYED")
            if self._clock() >= expires:
                raise ContractError("WALMART_CHILD_GRANT_EXPIRED")
        except (ContractError, InvalidToken, ValueError, TypeError, KeyError, store_exec.Rejected):
            return _deny("WALMART_CHILD_GRANT_DENIED")
        except Exception:
            return _deny("WALMART_CHILD_UNAVAILABLE")

        try:
            reply = self._execute(token, wire, self._store)
            data = _provider_data(reply, request)
            if token in canonical_json(data).decode("utf-8"):
                raise ContractError("WALMART_CHILD_RESULT_UNKNOWN")
            status = reply["status"]
            ok = 200 <= status < 300
            return {
                "success": True,
                "protocol": 3,
                "status_code": status,
                "store_code": self._store,
                "api_key": request.key,
                "request_id": request_id,
                "contract_sha256": sha256_hex(event["contract"]),
                "data": data if ok else None,
                "provider_error": None if ok else data,
            }
        except Exception:
            return _deny("WALMART_CHILD_RESULT_UNKNOWN")


class ChildRouteInvoker:
    """Main-server relay: inject a broker invoker and an owner-pinned SSH invoker."""

    def __init__(
        self,
        broker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
        child: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    ) -> None:
        self._broker = broker
        self._child = child

    def invoke(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        event = json.loads(canonical_json(dict(payload)))
        reply = self._broker(event)
        if (
            not isinstance(reply, Mapping)
            or set(reply) != {"success", "store_code", "request_id", "event_sha256", "grant"}
            or reply.get("success") is not True
            or reply.get("store_code") != event.get("store_code")
            or reply.get("request_id") != event.get("auth", {}).get("request_id")
            or reply.get("event_sha256") != sha256_hex(event)
            or not isinstance(reply.get("grant"), str)
            or not 1 <= len(reply["grant"]) <= MAX_GRANT_BYTES
        ):
            return _deny("WALMART_CHILD_ADMISSION_DENIED")
        return self._child({"event": event, "grant": reply["grant"]})
