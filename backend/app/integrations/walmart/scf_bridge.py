"""Protected SCF executor bridge; no Walmart credential is held in this module.

The cloud invoker is injected by the approved runtime.  Its deployment,
identity, signing, retry and SSM access are independently owner controlled.
"""

from __future__ import annotations

import base64
import binascii
import copy
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Protocol
from uuid import uuid4

from app.integrations.walmart import file_stage, public_wire
from app.integrations.walmart.client import WriteGuard, WriteLeaseLost, write_options
from app.integrations.walmart.contract_signing import ContractSigner, contract_risk, validate_actor
from app.integrations.walmart.contracts import ContractError, PreparedRequest, sha256_hex
from app.integrations.walmart.operations_catalog import PROTECTED_WRITE_KEYS


class GatewayRejected(RuntimeError):
    """A stable error code; never return an external exception or secret."""


class GatewayNotDispatched(GatewayRejected):
    """Local, proven pre-invocation refusal; never infer this from a remote error code."""


OwnerApproval = Callable[[Mapping[str, Any]], str]


class CloudInvoker(Protocol):
    def invoke(
        self, payload: Mapping[str, Any], *, write_guard: WriteGuard | None = None
    ) -> Mapping[str, Any]: ...


@dataclass(frozen=True, slots=True)
class SafeResult:
    status_code: int
    data: Any
    provider_error: Any = None
    content_type: str = "application/json"
    pdf: bytes | None = None
    # On-request report ZIP (response_kind "zip"): decoded bytes plus the report request id.
    zip_bytes: bytes | None = None
    report_request_id: str | None = None
    request_id: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    file_bytes: bytes | None = None
    verification_required: bool = False


MAX_PDF_BYTES = 4 * 1024 * 1024
MAX_ZIP_BYTES = 3 * 1024 * 1024 + 512 * 1024


class ProtectedScfBridge:
    """Build an approved cloud invocation and enforce a typed result envelope.

    Protocol version 1 (default) is the read-only contract: any non-2xx is rejected and
    the provider body is dropped. Version 2 is used for write operations: the executor
    returns Walmart's error body on non-2xx and a base64 PDF for label operations.

    Version 3 sends the signed contract itself (see ``contract_signing``); the cloud side
    then needs no per-operation allowlist. It requires a ``signer`` and an ``actor``.
    """

    def __init__(
        self,
        invoker: CloudInvoker,
        *,
        version: int = 1,
        signer: ContractSigner | None = None,
        function_name: str | None = None,
        owner_approval: OwnerApproval | None = None,
    ) -> None:
        if version not in (1, 2, 3):
            raise GatewayRejected("WALMART_BRIDGE_VERSION_INVALID")
        if version == 3 and (signer is None or not function_name):
            raise GatewayRejected("WALMART_SIGNER_REQUIRED")
        self._invoker = invoker
        self._version = version
        self._signer = signer
        self._function_name = function_name
        if owner_approval is not None and version != 3:
            raise GatewayRejected("WALMART_OWNER_APPROVAL_PROTOCOL_REQUIRED")
        self._owner_approval = owner_approval

    def execute(
        self,
        *,
        store_code: str,
        request: PreparedRequest,
        approval_ref: str | None,
        actor: Mapping[str, str] | None = None,
        write_guard: WriteGuard | None = None,
    ) -> SafeResult:
        write_options(actor, request.method, write_guard)
        if request.wire is not None and (self._version != 3 or self._owner_approval is None):
            raise GatewayNotDispatched("WALMART_OWNER_APPROVAL_PROTOCOL_REQUIRED")
        if request.key in PROTECTED_WRITE_KEYS and (
            self._version != 3 or self._owner_approval is None
        ):
            raise GatewayRejected("WALMART_OWNER_APPROVAL_PROTOCOL_REQUIRED")
        if request.is_write and not approval_ref:
            raise GatewayRejected("WALMART_WRITE_APPROVAL_REQUIRED")
        if self._version == 3:
            event = self._signed_event(
                store_code=store_code, request=request, approval_ref=approval_ref, actor=actor
            )
        else:
            event = {
                "version": self._version,
                "operation": "marketplace_call",
                "store_code": store_code,
                "api_key": request.key,
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "body": request.body,
                "approval_ref": approval_ref,
            }
            if self._version == 2:
                event["accept"] = request.response_kind
        if self._version == 3:
            encoded = public_wire.json_bytes(event)
            if len(encoded) > public_wire.INLINE_EVENT_MAX:
                raise GatewayNotDispatched("WALMART_REQUEST_TOO_LARGE")
            # ClientContext is JSON inside a TC3 JSON envelope. Reject oversized
            # escaped envelopes locally, before approval and actual invocation.
            if (
                request.wire is not None
                and len(public_wire.json_bytes({"ClientContext": encoded.decode("utf-8")})) + 1024
                > 6_000_000
            ):
                raise GatewayNotDispatched("WALMART_REQUEST_TOO_LARGE")
        write_options(actor, request.method, write_guard)
        if self._owner_approval is not None and (request.is_write or request.method != "GET"):
            if not approval_ref:
                raise GatewayRejected("WALMART_WRITE_APPROVAL_REQUIRED")
            try:
                expected_digest = sha256_hex(event)
                approved_digest = self._owner_approval(copy.deepcopy(event))
                if approved_digest != expected_digest or time.time() >= event["auth"]["expires_at"]:
                    raise ValueError
            except Exception:
                # The invoker has not been called. An approval failure must not
                # strand the business idempotency key in an unknown state.
                raise GatewayNotDispatched("WALMART_CLOUD_APPROVAL_DENIED") from None
        try:
            result = self._invoker.invoke(
                event, **write_options(actor, request.method, write_guard)
            )
        except WriteLeaseLost:
            raise
        except Exception:
            raise GatewayRejected("WALMART_GATEWAY_UNAVAILABLE") from None
        if not isinstance(result, Mapping):
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        if result.get("success") is not True:
            status = result.get("status")
            if (
                self._version == 3
                and isinstance(status, str)
                and status
                in {
                    "WALMART_CLOUD_APPROVAL_DENIED",
                    "WALMART_CLOUD_CONTRACT_DENIED",
                    "WALMART_CLOUD_KEY_DENIED",
                    "WALMART_CLOUD_QUOTA_DENIED",
                    "WALMART_CLOUD_CONTROL_UNAVAILABLE",
                    "WALMART_CLOUD_HALTED",
                    "WALMART_CLOUD_POLICY_REQUIRED",
                    "WALMART_RISK_CEILING_DENIED",
                    "WALMART_CONTRACT_MISMATCH",
                    "WALMART_REPLAY_STORE_REQUIRED",
                    "WALMART_PROVIDER_ERROR",
                    "WALMART_PROVIDER_RESPONSE_INVALID",
                    "WALMART_EXECUTOR_FAILURE",
                    "WALMART_OPERATION_MISMATCH",
                }
            ):
                logging.getLogger(__name__).warning(
                    "SCF rejected store=%s operation=%s request_id=%s reason=%s",
                    store_code,
                    request.key,
                    event["auth"]["request_id"],
                    status,
                )
            raise GatewayRejected("WALMART_GATEWAY_REJECTED")
        # The generic error decoder discards data. Never schedule a negative
        # report read-back when the response also carries possible acceptance.
        if (
            self._version == 3
            and request.key == "report_request_create"
            and result.get("status_code") == 429
            and (
                result.get("data") is not None
                or result.get("report_request_id") is not None
                or result.get("verification_required")
            )
        ):
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        if result.get("store_code") != store_code or result.get("api_key") != request.key:
            raise GatewayRejected("WALMART_GATEWAY_SCOPE_MISMATCH")
        if self._version == 3 and (
            result.get("protocol") != 3
            or result.get("contract_sha256") != sha256_hex(request.contract)
            or result.get("request_id") != event["auth"]["request_id"]
        ):
            raise GatewayRejected("WALMART_GATEWAY_SCOPE_MISMATCH")
        code = result.get("status_code")
        if type(code) is not int or code < 100 or code > 599:
            raise GatewayRejected("WALMART_PROVIDER_NOT_SUCCESSFUL")
        if self._version == 3 and request.key == "report_request_create" and code == 400:
            # The normal error decoder discards data. Never discard contradictory
            # acceptance evidence before the gateway classifies a rejection.
            if result.get("data") is not None or result.get("report_request_id") is not None:
                raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        if self._version == 1 and not 200 <= code <= 299:
            raise GatewayRejected("WALMART_PROVIDER_NOT_SUCCESSFUL")
        if request.wire is not None:
            if file_stage.staged_profile(request.wire) and 200 <= code < 300:
                if result.get("data") is not None:
                    try:
                        data = file_stage.read_response(
                            store_code, event["auth"]["request_id"], result["data"]
                        )
                    except file_stage.StageRejected as error:
                        # Invocation happened. Do not classify failure as not dispatched.
                        raise GatewayRejected(str(error)) from None
                    result = {**result, "data": data}
            reply = _decode_public_result(result, code=code, request=request)
        else:
            reply = decode_safe_result(result, code=code, response_kind=request.response_kind)
        if self._version == 3:
            return replace(reply, request_id=event["auth"]["request_id"])
        return reply

    def _signed_event(
        self,
        *,
        store_code: str,
        request: PreparedRequest,
        approval_ref: str | None,
        actor: Mapping[str, str] | None,
    ) -> dict[str, Any]:
        assert self._signer is not None and self._function_name is not None
        if request.contract is None:
            raise GatewayRejected("WALMART_CONTRACT_MISSING")
        try:
            actor_kind, actor_uid = validate_actor(actor)
        except ContractError:
            raise GatewayRejected("WALMART_ACTOR_INVALID") from None
        params = dict(request.params or {})
        contract = dict(request.contract)
        request_id = uuid4().hex
        try:
            body = file_stage.write_event_body(
                store=store_code, request_id=request_id, body=request.body, profile=request.wire
            )
        except file_stage.StageRejected as error:
            raise GatewayNotDispatched(str(error)) from None
        auth = self._signer.sign(
            store_code=store_code,
            function_name=self._function_name,
            contract=contract,
            method=request.method,
            path=request.path,
            params=params,
            body=body,
            response_kind=request.response_kind,
            actor={"kind": actor_kind, "uid": actor_uid},
            approval_ref=approval_ref,
            request_id=request_id,
        )
        return {
            "version": 3,
            "operation": "marketplace_call",
            "store_code": store_code,
            "function_name": self._function_name,
            "contract": contract,
            "method": request.method,
            "path": request.path,
            "params": params,
            "body": body,
            "accept": request.response_kind,
            "risk": contract_risk(request.method, request.key, contract),
            "approval_ref": approval_ref,
            "actor": {"kind": actor_kind, "uid": actor_uid},
            "auth": auth,
        }


def decode_safe_result(result: Mapping[str, Any], *, code: int, response_kind: str) -> SafeResult:
    """Decode the common bounded JSON/PDF/ZIP result for legacy and generic calls."""
    data = result.get("data")
    provider_error = result.get("provider_error")
    if _contains_secret_key(data) or _contains_secret_key(provider_error):
        raise GatewayRejected("WALMART_GATEWAY_SECRET_RESPONSE")
    raw_headers = result.get("headers", {})
    if not isinstance(raw_headers, Mapping):
        raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
    headers = public_wire.response_headers({}, raw_headers)
    if not 200 <= code <= 299:
        return SafeResult(
            status_code=code, data=None, provider_error=provider_error, headers=headers
        )
    if response_kind == "pdf":
        if not isinstance(data, Mapping) or data.get("content_type") != "application/pdf":
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        encoded = data.get("data_base64")
        if not isinstance(encoded, str) or len(encoded) > MAX_PDF_BYTES * 4 // 3 + 4:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        try:
            pdf = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID") from None
        if not pdf.startswith(b"%PDF") or len(pdf) > MAX_PDF_BYTES:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        return SafeResult(
            status_code=code, data=None, content_type="application/pdf", pdf=pdf, headers=headers
        )
    if response_kind == "zip":
        if not isinstance(data, Mapping) or data.get("content_type") != "application/zip":
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        encoded = data.get("data_base64")
        if not isinstance(encoded, str) or len(encoded) > MAX_ZIP_BYTES * 4 // 3 + 4:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        try:
            blob = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID") from None
        if not blob.startswith(b"PK") or len(blob) > MAX_ZIP_BYTES:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        request_id = data.get("request_id")
        return SafeResult(
            status_code=code,
            data=None,
            content_type="application/zip",
            zip_bytes=blob,
            report_request_id=request_id if isinstance(request_id, str) else None,
            headers=headers,
        )
    return SafeResult(status_code=code, data=data, headers=headers)


def _contains_secret_key(value: Any, depth: int = 0) -> bool:
    if depth > 20:
        return True
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = "".join(x for x in str(key).lower() if x.isalnum())
            if normalized in {
                "accesstoken",
                "refreshtoken",
                "clientsecret",
                "clientid",
                "authorization",
                "password",
                "secretkey",
            }:
                return True
            if _contains_secret_key(item, depth + 1):
                return True
    elif isinstance(value, list):
        return len(value) > 10000 or any(_contains_secret_key(x, depth + 1) for x in value)
    return False


def _decode_public_result(
    result: Mapping[str, Any], *, code: int, request: PreparedRequest
) -> SafeResult:
    assert request.wire is not None
    data, error = result.get("data"), result.get("provider_error")
    if _contains_secret_key(data) or _contains_secret_key(error):
        raise GatewayRejected("WALMART_GATEWAY_SECRET_RESPONSE")
    raw_headers = result.get("headers", {})
    if not isinstance(raw_headers, dict):
        raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
    headers = public_wire.response_headers(request.wire, raw_headers)
    pending = result.get("verification_required")
    if type(pending) is not bool or pending != (request.is_write and 200 <= code < 300):
        raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
    if not 200 <= code < 300:
        return SafeResult(code, None, provider_error=error, headers=headers)
    if pending and not request.wire.get("return_write_response", False):
        if data != {"accepted": True}:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        return SafeResult(code, data, headers=headers, verification_required=True)
    if (
        code == 202
        and data is None
        and request.response_kind == "file"
        and request.wire.get("pending_file")
    ):
        return SafeResult(code, None, headers=headers, verification_required=pending)
    if code == 204 and data is None:
        return SafeResult(code, None, headers=headers, verification_required=pending)
    media = result.get("content_type")
    if media not in request.wire["response_media"]:
        raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
    if request.response_kind in {"file", "pdf", "zip"}:
        if not isinstance(data, dict) or data.get("content_type") != media:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        encoded = data.get("data_base64")
        limit = request.wire["max_response_bytes"]
        if not isinstance(encoded, str) or len(encoded) > (limit + 2) // 3 * 4:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID") from None
        if len(raw) > limit:
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        if request.response_kind == "pdf" and not raw.startswith(b"%PDF"):
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        if request.response_kind == "zip" and not raw.startswith(b"PK"):
            raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
        return SafeResult(
            code,
            None,
            content_type=media,
            headers=headers,
            file_bytes=raw,
            pdf=raw if request.response_kind == "pdf" else None,
            zip_bytes=raw if request.response_kind == "zip" else None,
            verification_required=pending,
        )
    if request.response_kind in {"text", "xml"} and not isinstance(data, str):
        raise GatewayRejected("WALMART_GATEWAY_RESPONSE_INVALID")
    return SafeResult(
        code, data, content_type=media, headers=headers, verification_required=pending
    )
