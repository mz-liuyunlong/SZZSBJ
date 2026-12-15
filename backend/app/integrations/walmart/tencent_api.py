"""Restricted Tencent Cloud TC3 API transport for SCF Invoke and SSM GetSecretValue.

Runtime credentials are injected by the owner-controlled environment. No static
keys, logging of headers, arbitrary API host, or action escalation is permitted.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

_ENDPOINTS = {
    "ssm": ("ssm.tencentcloudapi.com", "GetSecretValue", "2019-09-23"),
    "scf": ("scf.tencentcloudapi.com", "Invoke", "2018-04-16"),
}
MAX_BYTES = 1024 * 1024
MAX_SCF_RESPONSE_BYTES = 12 * 1024 * 1024
DEFAULT_TC_TIMEOUT_SECONDS = 12.0
# Deployment contract: initialization <= 60s and execution <= 180s.
# Leave 30s for response/network overhead within synchronous Invoke's 300s ceiling.
PROTECTED_SCF_READ_TIMEOUT_SECONDS = 270.0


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


def _require_protected_marketplace_invocation(payload: dict[str, Any]) -> None:
    """Defense in depth; actual SCF identity and cloud policy remain independent."""
    if os.environ.get("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "").strip() != "protected-shared":
        return
    name = payload.get("FunctionName")
    if not isinstance(name, str) or not (
        name.startswith("szzsbj-walmart-") and name.endswith("-executor")
    ):
        return  # Other services, including the token broker, are not marketplace calls.
    if payload.get("Qualifier") != "protected-shared":
        raise TencentApiRejected("WALMART_USE_PUBLIC_GATEWAY")
    try:
        event = json.loads(payload["ClientContext"])
        if isinstance(event, dict) and (
            event.get("operation") == "health"
            or (event.get("operation") == "marketplace_call" and event.get("version") == 3)
        ):
            return
    except (KeyError, TypeError, ValueError):
        pass
    raise TencentApiRejected("WALMART_USE_PUBLIC_GATEWAY")


class TencentApiClient:
    """One allowlisted Tencent action per service, with bounded responses."""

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

    def request(self, service: str, payload: dict[str, Any]) -> dict[str, Any]:
        if service not in _ENDPOINTS:
            raise TencentApiRejected("TC_SERVICE_NOT_ALLOWED")
        if service == "scf":
            _require_protected_marketplace_invocation(payload)
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        if len(body) > MAX_BYTES:
            raise TencentApiRejected("TC_REQUEST_TOO_LARGE")
        host = _ENDPOINTS[service][0]
        headers = tc3_headers(
            service, body, self._identity, region="ap-guangzhou", timestamp=int(time.time())
        )
        try:
            timeout = (
                httpx.Timeout(self._scf_read_timeout, connect=5.0, write=12.0, pool=5.0)
                if service == "scf" and self._scf_read_timeout != DEFAULT_TC_TIMEOUT_SECONDS
                else DEFAULT_TC_TIMEOUT_SECONDS
            )
            with httpx.Client(
                timeout=timeout, transport=self._transport, trust_env=False, follow_redirects=False
            ) as client:
                limit = self._scf_response_limit if service == "scf" else MAX_BYTES
                with client.stream(
                    "POST", f"https://{host}/", content=body, headers=headers
                ) as response:
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        if len(content) + len(chunk) > limit:
                            raise TencentApiRejected("TC_RESPONSE_TOO_LARGE")
                        content.extend(chunk)
                    response_data = json.loads(content)
            item = response_data["Response"]
            if not isinstance(item, dict) or "Error" in item:
                raise TencentApiRejected("TC_REMOTE_REJECTED")
            return item
        except TencentApiRejected:
            raise
        except Exception:
            raise TencentApiRejected("TC_TRANSPORT_ERROR") from None
