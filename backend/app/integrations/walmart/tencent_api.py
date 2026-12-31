"""Restricted Tencent Cloud TC3 API transport for SCF Invoke and SSM GetSecretValue.

Runtime credentials are injected by the owner-controlled environment. No static
keys, logging of headers, arbitrary API host, or action escalation is permitted.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.integrations.walmart.client import (
    WriteGuard,
    WriteLeaseLost,
    remaining_seconds,
    write_options,
)

_ENDPOINTS = {
    "ssm": ("ssm.tencentcloudapi.com", "GetSecretValue", "2019-09-23"),
    "scf": ("scf.tencentcloudapi.com", "Invoke", "2018-04-16"),
}
MAX_BYTES = 1024 * 1024
MAX_PUBLIC_SCF_REQUEST_BYTES = 6_000_000
MAX_SCF_RESPONSE_BYTES = 12 * 1024 * 1024
DEFAULT_TC_TIMEOUT_SECONDS = 12.0
# Deployment contract: initialization <= 60s and execution <= 180s.
# Leave 30s for response/network overhead within synchronous Invoke's 300s ceiling.
PROTECTED_SCF_READ_TIMEOUT_SECONDS = 270.0
_STORE_FUNCTION = re.compile(r"szzsbj-walmart-((?:hk|cn)[0-9]{4})-(executor|token-broker)")


class TencentApiRejected(RuntimeError):
    """Stable code, never expose provider body or credential contents."""


@dataclass(frozen=True, slots=True, repr=False)
class TemporaryTencentIdentity:
    secret_id: str
    secret_key: str
    session_token: str

    def __repr__(self) -> str:
        return "TemporaryTencentIdentity([REDACTED])"

    @classmethod
    def from_environment(cls) -> TemporaryTencentIdentity:
        return cls(
            os.getenv("TENCENTCLOUD_SECRETID", ""),
            os.getenv("TENCENTCLOUD_SECRETKEY", ""),
            os.getenv("TENCENTCLOUD_SESSIONTOKEN", ""),
        )


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def tc3_headers(
    service: str,
    body: bytes,
    identity: TemporaryTencentIdentity,
    *,
    region: str,
    timestamp: int,
) -> dict[str, str]:
    if service not in _ENDPOINTS:
        raise TencentApiRejected("TC_SERVICE_NOT_ALLOWED")
    if not identity.secret_id or not identity.secret_key or not identity.session_token:
        raise TencentApiRejected("TC_IDENTITY_NOT_CONFIGURED")
    if region != "ap-guangzhou":
        raise TencentApiRejected("TC_REGION_NOT_ALLOWED")
    host, action, version = _ENDPOINTS[service]
    day = datetime.fromtimestamp(timestamp, ZoneInfo("UTC")).strftime("%Y-%m-%d")
    scope = f"{day}/{service}/tc3_request"
    content_type = "application/json; charset=utf-8"
    request = (
        "POST\n/\n\n"
        + f"content-type:{content_type}\nhost:{host}\n\n"
        + "content-type;host\n"
        + hashlib.sha256(body).hexdigest()
    )
    to_sign = (
        f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n" + hashlib.sha256(request.encode()).hexdigest()
    )
    secret = _hmac(
        _hmac(_hmac(("TC3" + identity.secret_key).encode(), day), service), "tc3_request"
    )

    signature = hmac.new(secret, to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "Content-Type": content_type,
        "Authorization": (
            f"TC3-HMAC-SHA256 Credential={identity.secret_id}/{scope}, "
            f"SignedHeaders=content-type;host, Signature={signature}"
        ),
        "X-TC-Action": action,
        "X-TC-Version": version,
        "X-TC-Region": region,
        "X-TC-Timestamp": str(timestamp),
        "X-TC-Token": identity.session_token,
    }


def _store_function(payload: dict[str, Any]) -> re.Match[str] | None:
    name = payload.get("FunctionName")
    return _STORE_FUNCTION.fullmatch(name) if isinstance(name, str) else None


def _public_wire_invocation(payload: dict[str, Any]) -> bool:
    """Higher transport cap only for the store-bound signed shared executor."""
    target = _store_function(payload)
    if (
        target is None
        or target.group(2) != "executor"
        or payload.get("Qualifier") != "protected-shared"
        or payload.get("Namespace", "default") != "default"
        or payload.get("InvocationType") != "RequestResponse"
    ):
        return False
    try:
        event = json.loads(payload["ClientContext"])
        return (
            isinstance(event, dict)
            and event.get("version") == 3
            and event.get("operation") == "marketplace_call"
            and event.get("store_code") == target.group(1).upper()
            and event.get("function_name") == payload["FunctionName"]
            and isinstance(event.get("auth"), dict)
            and isinstance(event.get("contract"), dict)
            and isinstance(event["contract"].get("wire"), dict)
        )
    except (ValueError, TypeError, KeyError):
        return False


def _require_protected_marketplace_invocation(payload: dict[str, Any]) -> None:
    """Defense in depth; the actual cloud authority must be independent.

    This is the Walmart-specific TC3 client, not a general SCF invoker.
    Strict mode admits only reviewed per-store targets in the default namespace.
    """
    if (
        os.environ.get("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared").strip()
        != "protected-shared"
    ):
        raise TencentApiRejected("WALMART_PUBLIC_EXECUTION_MODE_INVALID")
    target = _store_function(payload)
    if target is not None and target.group(2) != "executor":
        raise TencentApiRejected("WALMART_USE_PUBLIC_GATEWAY")
    if target is None or payload.get("Namespace", "default") != "default":
        raise TencentApiRejected("WALMART_USE_PUBLIC_GATEWAY")
    from app.integrations.walmart.scf_bridge import signed_dispatch

    store = target.group(1)
    try:
        event = json.loads(payload["ClientContext"])
        if not isinstance(event, dict):
            raise ValueError
        if payload.get("Qualifier") == "protected-shared" and (
            event.get("operation") == "health"
            or (
                event.get("operation") == "marketplace_call"
                and type(event.get("version")) is int
                and event.get("version") == 3
                and event.get("store_code") == store.upper()
                and event.get("function_name") == payload.get("FunctionName")
                and signed_dispatch(event)
            )
        ):
            return
    except (KeyError, TypeError, ValueError):
        pass
    raise TencentApiRejected("WALMART_USE_PUBLIC_GATEWAY")


def guarded_options(payload, guard):
    try:
        event = json.loads(payload.get("ClientContext", "{}"))
    except (TypeError, ValueError):
        event = None
    options = {}
    if isinstance(event, dict) and isinstance(event.get("actor"), dict):
        options = write_options(event["actor"], event.get("method"), guard)
    if guard is not None and not options:
        raise WriteLeaseLost("SYNC_LOCK_LEASE_LOST")
    return options


def _send_extensions(guard, timeout):
    # HTTPX phase timeouts alone cannot account for queueing, TLS or a
    # connection being reselected. Recheck every httpcore send attempt.
    limits = httpx.Timeout(timeout).as_dict()

    def check():
        left = remaining_seconds(guard)
        for phase in limits:
            limits[phase] = min(limits[phase], left)

    def trace(name, info):
        if name.endswith(
            (
                ".connect_tcp.started",
                ".start_tls.started",
                ".send_request_headers.started",
                ".send_request_body.started",
            )
        ):
            check()
            if "timeout" in info:
                info["timeout"] = limits["connect"]

    check()
    return {"trace": trace, "timeout": limits}


class TencentApiClient:
    """One allowlisted Tencent action per service, with bounded responses."""

    class EnrollmentNotConfigured(TencentApiRejected):
        """Only an explicit missing enrollment record may enter the waiting state."""

    def __init__(
        self,
        identity: TemporaryTencentIdentity,
        *,
        transport: httpx.BaseTransport | None = None,
        scf_response_limit: int = MAX_BYTES,
        scf_read_timeout: float = DEFAULT_TC_TIMEOUT_SECONDS,
    ) -> None:
        if scf_read_timeout not in (
            DEFAULT_TC_TIMEOUT_SECONDS,
            PROTECTED_SCF_READ_TIMEOUT_SECONDS,
        ):
            raise TencentApiRejected("TC_TIMEOUT_INVALID")
        self._scf_read_timeout = scf_read_timeout
        if not MAX_BYTES <= scf_response_limit <= MAX_SCF_RESPONSE_BYTES:
            raise TencentApiRejected("TC_RESPONSE_LIMIT_INVALID")
        self._identity = identity
        self._transport = transport
        self._scf_response_limit = scf_response_limit

    def request(
        self, service: str, payload: dict[str, Any], *, write_guard: WriteGuard | None = None
    ) -> dict[str, Any]:
        if service not in _ENDPOINTS:
            raise TencentApiRejected("TC_SERVICE_NOT_ALLOWED")
        guarded = False
        if service == "scf":
            _require_protected_marketplace_invocation(payload)
            guarded = bool(guarded_options(payload, write_guard))
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        limit = (
            MAX_PUBLIC_SCF_REQUEST_BYTES
            if service == "scf" and _public_wire_invocation(payload)
            else MAX_BYTES
        )
        if len(body) > limit:
            raise TencentApiRejected("TC_REQUEST_TOO_LARGE")
        host = _ENDPOINTS[service][0]
        headers = tc3_headers(
            service, body, self._identity, region="ap-guangzhou", timestamp=int(time.time())
        )
        try:
            read_timeout = (
                self._scf_read_timeout if service == "scf" else DEFAULT_TC_TIMEOUT_SECONDS
            )
            timeout = (
                httpx.Timeout(read_timeout, connect=5.0, write=12.0, pool=5.0)
                if read_timeout != DEFAULT_TC_TIMEOUT_SECONDS
                else DEFAULT_TC_TIMEOUT_SECONDS
            )
            with httpx.Client(
                timeout=timeout, transport=self._transport, trust_env=False, follow_redirects=False
            ) as client:
                limit = self._scf_response_limit if service == "scf" else MAX_BYTES
                options = {}
                if guarded:
                    options["extensions"] = _send_extensions(write_guard, timeout)
                with client.stream(
                    "POST", f"https://{host}/", content=body, headers=headers, **options
                ) as response:
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        if len(content) + len(chunk) > limit:
                            raise TencentApiRejected("TC_RESPONSE_TOO_LARGE")
                        content.extend(chunk)
                    response_data = json.loads(content)
            item = response_data["Response"]
            if (
                service == "ssm"
                and isinstance(item, dict)
                and isinstance(item.get("Error"), dict)
                and item["Error"].get("Code") == "ResourceNotFound"
                and re.fullmatch(
                    r"walmart-enrollment-(?:HK|CN)[0-9]{4}", payload.get("SecretName", "")
                )
                and payload.get("VersionId") == "v1"
            ):
                raise self.EnrollmentNotConfigured("WALMART_ENROLLMENT_WAITING")
            if not isinstance(item, dict) or "Error" in item:
                raise TencentApiRejected("TC_REMOTE_REJECTED")
            return item
        except (TencentApiRejected, WriteLeaseLost):
            raise
        except Exception:
            raise TencentApiRejected("TC_TRANSPORT_ERROR") from None
