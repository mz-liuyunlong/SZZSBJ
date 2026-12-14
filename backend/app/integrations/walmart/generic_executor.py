"""Authenticate v4 and enforce an optional cloud-owned restriction before transport."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from app.integrations.walmart.contract_signing import ContractVerifier
from app.integrations.walmart.contracts import ContractError, PreparedRequest, canonical_json
from app.integrations.walmart.generic_protocol import MAX_RESULT_BYTES, VERSION
from app.integrations.walmart.https_transport import TransportRejected
from app.integrations.walmart.scf_bridge import _contains_secret_key

# Only reviewed error codes may cross the restricted executor boundary.
_RESTRICTED_ERROR_CODES = frozenset(
    {
        "WALMART_CANONICAL_JSON_INVALID",
        "WALMART_CLOUD_CONTROL_UNAVAILABLE",
        "WALMART_CLOUD_HALTED",
        "WALMART_CLOUD_KEY_DENIED",
        "WALMART_CLOUD_QUOTA_DENIED",
        "WALMART_EVENT_INVALID",
        "WALMART_FUNCTION_MISMATCH",
        "WALMART_GENERIC_OPERATION_DENIED",
        "WALMART_GENERIC_POLICY_INVALID",
        "WALMART_OPERATION_INVALID",
        "WALMART_PARAMS_INVALID",
        "WALMART_PROVIDER_ERROR",
        "WALMART_PROVIDER_RESPONSE_TOO_LARGE",
        "WALMART_PROVIDER_SENSITIVE_RESPONSE",
        "WALMART_REPLAY_CACHE_FULL",
        "WALMART_REPLAY_STORE_UNAVAILABLE",
        "WALMART_REQUEST_ID_INVALID",
        "WALMART_REQUEST_TOO_LARGE",
        "WALMART_RESPONSE_INVALID",
        "WALMART_RESPONSE_SENSITIVE",
        "WALMART_RESPONSE_TOO_LARGE",
        "WALMART_SECRET_UNAVAILABLE",
        "WALMART_SIGNATURE_EXPIRED",
        "WALMART_SIGNATURE_INVALID",
        "WALMART_SIGNATURE_KEY_UNKNOWN",
        "WALMART_SIGNATURE_REPLAYED",
        "WALMART_SIGNATURE_TTL_INVALID",
        "WALMART_STORE_NOT_AUTHORIZED",
        "WALMART_TOKEN_INVALID",
        "WALMART_TOKEN_REJECTED",
        "WALMART_TRANSPORT_FAILURE",
    }
)


class GenericTransport(Protocol):
    def execute(self, *, store_code: str, request: PreparedRequest) -> tuple[int, Any]: ...


def execute_generic_event(
    event: Mapping[str, Any],
    *,
    verifier: ContractVerifier,
    store: str,
    transport: GenericTransport,
    authorize: Callable[[PreparedRequest], None] | None = None,
) -> dict[str, Any]:
    try:
        if event.get("store_code") != store:
            raise ContractError("WALMART_STORE_NOT_AUTHORIZED")
        request = verifier.verify_generic(event)
        if authorize is not None:
            authorize(request)
        status, data = transport.execute(store_code=store, request=request)
        if type(status) is not int or not 100 <= status <= 599:
            raise ContractError("WALMART_PROVIDER_ERROR")
        if _contains_secret_key(data):
            raise ContractError("WALMART_PROVIDER_SENSITIVE_RESPONSE")
        success = 200 <= status < 300
        provider_error = None
        if not success:
            # Restricted callers must not receive arbitrary upstream diagnostics.
            provider_error = {"code": "WALMART_PROVIDER_ERROR"} if authorize is not None else data
        result = {
            "success": True,
            "protocol": VERSION,
            "store_code": store,
            "request_id": event["auth"]["request_id"],
            "status_code": status,
            "data": data if success else None,
            "provider_error": provider_error,
        }
        if len(canonical_json(result)) > MAX_RESULT_BYTES:
            raise ContractError("WALMART_PROVIDER_RESPONSE_TOO_LARGE")
        return result
    except (ContractError, TransportRejected) as error:
        code = str(error)
        if authorize is not None:
            if code not in _RESTRICTED_ERROR_CODES:
                code = "WALMART_EXECUTOR_FAILURE"
        elif not re.fullmatch(r"WALMART_[A-Z0-9_]{1,64}", code):
            code = "WALMART_EXECUTOR_FAILURE"
        return {"success": False, "status": code}
    except Exception:
        return {"success": False, "status": "WALMART_EXECUTOR_FAILURE"}
