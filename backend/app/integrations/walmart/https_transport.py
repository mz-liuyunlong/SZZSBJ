"""HTTPS-only Walmart transport for a separately authorized cloud executor.

This module does not acquire or expose SSM secrets. Credentials must be injected
by an owner-controlled secret resolver inside the protected SCF runtime.
Use a dedicated private CONNECT proxy or an explicitly owner-approved VPC
egress route. No fallback, redirects, arbitrary hosts or local proxy discovery.
"""

from __future__ import annotations

import base64
import io
import ipaddress
import json
import logging
import re
import struct
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import httpx

from app.integrations.walmart import public_wire
from app.integrations.walmart.contracts import PreparedRequest

WALMART_HOST = "https://marketplace.walmartapis.com"
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_PDF_RESPONSE_BYTES = 4 * 1024 * 1024  # base64 stays under the 5.5MB result cap
MAX_ERROR_RESPONSE_BYTES = 64 * 1024
MAX_TOKEN_RESPONSE_BYTES = 16 * 1024
PROTECTED_TOKEN_TIMEOUT_SECONDS = 12.0
PROTECTED_REPORT_ZIP_TIMEOUT_SECONDS = 30.0
MAX_ZIP_RESPONSE_BYTES = 3 * 1024 * 1024 + 512 * 1024
MAX_ZIP_UNCOMPRESSED_SCAN_BYTES = 64 * 1024 * 1024
MAX_ZIP_ENTRIES_SCAN = 10_000
MAX_ZIP_CENTRAL_DIRECTORY_SCAN_BYTES = 8 * 1024 * 1024
MAX_ZIP_SCAN_DEPTH = 3
_PRIVATE_NETS = tuple(
    ipaddress.ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


class TransportRejected(RuntimeError):
    """Never return remote provider body, headers, token or credentials."""


@dataclass(frozen=True, slots=True, repr=False)
class ClientCredentials:
    client_id: str
    client_secret: str

    def __repr__(self) -> str:
        return "ClientCredentials([REDACTED])"


class SecretResolver(Protocol):
    def get_store_credentials(self, store_code: str) -> ClientCredentials: ...


def _private_proxy(url: str) -> str:
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "http" or not parsed.hostname or not parsed.port:
            raise ValueError
        if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            raise ValueError
        if parsed.port < 1 or parsed.port > 65535:
            raise ValueError
        address = ipaddress.ip_address(parsed.hostname)
        if address.version != 4 or not any(address in network for network in _PRIVATE_NETS):
            raise ValueError
        return url
    except (ValueError, AttributeError):
        raise TransportRejected("WALMART_PRIVATE_EGRESS_REQUIRED") from None


class WalmartHttpsTransport:
    """Runs under the cloud security owner only; never in the public API route.

    The proxy owner must enforce private network admission, dedicated egress IP,
    and CONNECT restricted to marketplace.walmartapis.com:443. This transport
    verifies Walmart TLS using the OS trust store and does not trust env proxies.
    """

    def __init__(
        self,
        *,
        proxy_by_store: Mapping[str, str],
        secret_resolver: SecretResolver,
        timeout: float = 12.0,
        pass_provider_errors: bool = False,
        protected_contracts: bool = False,
        direct_bound_store: str | None = None,
    ) -> None:
        if direct_bound_store is not None and (
            not protected_contracts
            or proxy_by_store
            or not re.fullmatch(r"(?:HK|CN)[0-9]{4}", direct_bound_store)
        ):
            raise TransportRejected("WALMART_DIRECT_EGRESS_NOT_APPROVED")
        self._direct_store = direct_bound_store
        self._proxies = {store: _private_proxy(url) for store, url in proxy_by_store.items()}
        self._secrets = secret_resolver
        self._timeout = timeout
        # Write runtime: a Walmart 4xx/5xx is returned (status, sanitized JSON body) instead of
        # being collapsed into WALMART_HTTP_ERROR, so the business side can show the reason.
        self._pass_provider_errors = pass_provider_errors
        self._protected_contracts = protected_contracts
        logging.getLogger("httpx").setLevel(logging.WARNING)

    def execute(self, *, store_code: str, request: PreparedRequest) -> tuple[int, Any]:
        return self._execute(store_code, request, {})

    def execute_with_rate_headers(
        self, *, store_code: str, request: PreparedRequest
    ) -> tuple[int, Any, dict[str, str]]:
        # Keep metadata local to this invocation, even when transports are shared.
        headers: dict[str, str] = {}
        status, data = self._execute(store_code, request, headers)
        return status, data, headers

    def _execute(
        self, store_code: str, request: PreparedRequest, rate_headers: dict[str, str]
    ) -> tuple[int, Any]:
        proxy = self._proxies.get(store_code)
        if self._direct_store is not None:
            if store_code != self._direct_store:
                raise TransportRejected("WALMART_STORE_NOT_AUTHORIZED")
            # This branch is only shipped in the executor, not the token broker.
            from app.integrations.walmart.contracts import ContractError
            from app.integrations.walmart.generic_protocol import validate_path

            try:
                if request.wire is not None:
                    public_wire.validate_public_path(request.path)
                else:
                    validate_path(request.path)
            except (ContractError, public_wire.WireRejected):
                raise TransportRejected("WALMART_OPERATION_INVALID") from None
        elif proxy is None:
            raise TransportRejected("WALMART_PRIVATE_EGRESS_REQUIRED")
        if request.wire is None and (
            not request.path.startswith("/v3/") or "//" in request.path or ".." in request.path
        ):
            raise TransportRejected("WALMART_OPERATION_INVALID")
        wire_kwargs: dict[str, Any] = {}
        wire_headers: dict[str, str] = {}
        if request.wire is not None:
            if self._direct_store is None or not self._protected_contracts:
                raise TransportRejected("WALMART_DIRECT_EGRESS_NOT_APPROVED")
            try:
                public_wire.validate_store_headers(
                    request.wire, request.headers, store_code, request.query
                )
                limit = public_wire.body_limit(request.wire, request.query)
                wire_kwargs, wire_headers = public_wire.encode_body(
                    request.body, request.content_type, limit
                )
                for name, value in request.headers.items():
                    wire_headers[public_wire.header_name(name)] = public_wire.header_value(value)
                wire_headers["Accept"] = (
                    "application/json"
                    if request.wire.get("download") is not None
                    else ", ".join(request.wire["response_media"])
                )
            except public_wire.WireRejected as error:
                raise TransportRejected(str(error)) from None
        if request.method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise TransportRejected("WALMART_OPERATION_INVALID")
        wants_zip = request.wire is None and request.response_kind == "zip"
        report_id = request.query.get("requestId") if wants_zip else None
        if wants_zip and not (
            self._protected_contracts
            and request.method == "GET"
            and not request.is_write
            and request.key == "report_download"
            and request.path == "/v3/reports/downloadReport"
            and isinstance(report_id, str)
            and 1 <= len(report_id) <= 256
        ):
            raise TransportRejected("WALMART_OPERATION_INVALID")
        try:
            credentials = self._secrets.get_store_credentials(store_code)
            if not credentials.client_id or not credentials.client_secret:
                raise TransportRejected("WALMART_SECRET_UNAVAILABLE")
            encoded = base64.b64encode(
                f"{credentials.client_id}:{credentials.client_secret}".encode()
            ).decode()
            with httpx.Client(
                proxy=proxy, timeout=self._timeout, follow_redirects=False, trust_env=False
            ) as client:
                with client.stream(
                    "POST",
                    WALMART_HOST + "/v3/token",
                    data={"grant_type": "client_credentials"},
                    timeout=(
                        min(self._timeout, PROTECTED_TOKEN_TIMEOUT_SECONDS)
                        if self._protected_contracts
                        else self._timeout
                    ),
                    headers={
                        "Authorization": "Basic " + encoded,
                        "Accept": "application/json",
                        "WM_SVC.NAME": "Walmart Marketplace",
                        "WM_QOS.CORRELATION_ID": str(uuid4()),
                    },
                ) as token_response:
                    if token_response.status_code != 200:
                        raise TransportRejected("WALMART_TOKEN_REJECTED")
                    token_data = _bounded_json(token_response, MAX_TOKEN_RESPONSE_BYTES)
                token = token_data.get("access_token")
                if not isinstance(token, str) or not token:
                    raise TransportRejected("WALMART_TOKEN_INVALID")
                response_secrets = (token, credentials.client_secret, credentials.client_id)
                wants_pdf = getattr(request, "response_kind", "json") == "pdf"
                kwargs: dict[str, Any] = {
                    "params": dict(request.query),
                    "headers": {
                        "WM_SEC.ACCESS_TOKEN": token,
                        "WM_SVC.NAME": "Walmart Marketplace",
                        "WM_QOS.CORRELATION_ID": str(uuid4()),
                        "WM_MARKET": "US",
                        "Accept": "application/pdf" if wants_pdf else "application/json",
                    },
                }
                if request.wire is not None:
                    kwargs.update(wire_kwargs)
                    kwargs["headers"].update(wire_headers)
                    if request.wire.get("lowercase_market"):
                        kwargs["headers"]["WM_MARKET"] = "us"
                    # Only a signed, approved wire profile can request this.
                    # The fixed Walmart origin never follows redirects. Nothing
                    # from the caller can set Authorization.
                    if request.wire.get("provider_basic"):
                        kwargs["headers"]["Authorization"] = "Basic " + encoded
                elif request.body is not None:
                    if request.content_type == "application/json":
                        kwargs["json"] = request.body
                    else:
                        encoded, body_headers = public_wire.encode_body(
                            request.body, request.content_type, public_wire.INLINE_BODY_MAX
                        )
                        kwargs.update(encoded)
                        kwargs["headers"].update(body_headers)
                with client.stream(
                    request.method, WALMART_HOST + request.path, **kwargs
                ) as response:
                    if request.wire is not None:
                        result = _public_response(client, response, request, token, credentials)
                        return result.status, result
                    if self._protected_contracts:
                        for name, value in public_wire.response_headers(
                            {}, getattr(response, "headers", {})
                        ).items():
                            if name != "wm_qos.correlation_id" and not _contains_sensitive_bytes(
                                value.encode(), response_secrets
                            ):
                                rate_headers[name] = value
                    if response.status_code < 200 or response.status_code >= 300:
                        if not self._pass_provider_errors:
                            raise TransportRejected("WALMART_HTTP_ERROR")
                        error_raw = _bounded_bytes(response, MAX_ERROR_RESPONSE_BYTES)
                        if _contains_sensitive_bytes(error_raw, response_secrets):
                            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
                        try:
                            error_body = json.loads(error_raw)
                        except (ValueError, UnicodeDecodeError):
                            error_body = {
                                "text": error_raw.decode("utf-8", errors="replace")[:2000]
                            }
                        if _has_sensitive_keys(error_body, secrets=response_secrets):
                            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
                        return response.status_code, error_body
                    if (
                        self._protected_contracts
                        and response.status_code == 204
                        and request.response_kind == "json"
                    ):
                        if _bounded_bytes(response, MAX_RESPONSE_BYTES):
                            raise TransportRejected("WALMART_RESPONSE_INVALID")
                        return 204, None
                    if wants_pdf:
                        pdf = _bounded_bytes(response, MAX_PDF_RESPONSE_BYTES)
                        if _contains_sensitive_bytes(pdf, response_secrets):
                            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
                        if not pdf.startswith(b"%PDF"):
                            raise TransportRejected("WALMART_RESPONSE_INVALID")
                        return response.status_code, {
                            "content_type": "application/pdf",
                            "data_base64": base64.b64encode(pdf).decode("ascii"),
                        }
                    result = _bounded_json(response, MAX_RESPONSE_BYTES)
                    status = response.status_code
                if wants_zip:
                    return _fetch_protected_report_zip(
                        client,
                        status,
                        result,
                        expected_request_id=report_id,
                        secrets=(token, credentials.client_secret, credentials.client_id),
                        timeout=min(self._timeout, PROTECTED_REPORT_ZIP_TIMEOUT_SECONDS),
                    )
                if not isinstance(result, (dict, list)):
                    raise TransportRejected("WALMART_RESPONSE_INVALID")
                if _has_sensitive_keys(result, secrets=response_secrets):
                    raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
                return response.status_code, result
        except TransportRejected:
            raise
        except public_wire.WireRejected as error:
            raise TransportRejected(str(error)) from None
        except Exception:
            raise TransportRejected("WALMART_TRANSPORT_FAILURE") from None


def _bounded_bytes(response: httpx.Response, limit: int) -> bytes:
    size = 0
    chunks: list[bytes] = []
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > limit:
            raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
        chunks.append(chunk)
    return b"".join(chunks)


def _bounded_json(response: httpx.Response, limit: int) -> Any:
    """Bound in-memory JSON before parsing; never expose provider response text."""
    try:
        return json.loads(_bounded_bytes(response, limit))
    except (ValueError, UnicodeDecodeError):
        raise TransportRejected("WALMART_RESPONSE_INVALID") from None


def _bounded_json_or_text(response: httpx.Response, limit: int) -> Any:
    """Provider error bodies: JSON when possible, otherwise a short text excerpt."""
    raw = _bounded_bytes(response, limit)
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return {"text": raw.decode("utf-8", errors="replace")[:2000]}


def _contains_sensitive_bytes(raw: bytes, secrets: tuple[str, ...]) -> bool:
    """Reject literal, URL-encoded and base64 credential echoes in binary bodies."""
    text = raw.decode("utf-8", errors="ignore")
    decoded = unquote(text)
    decoded_bytes = decoded.encode("utf-8", errors="ignore")
    for secret in secrets:
        if not secret:
            continue
        encoded = secret.encode("utf-8")
        if (
            encoded in raw
            or encoded in decoded_bytes
            or base64.b64encode(encoded) in raw
            or base64.urlsafe_b64encode(encoded) in raw
        ):
            return True
    return False


def _has_sensitive_keys(value: Any, depth: int = 0, *, secrets: tuple[str, ...] = ()) -> bool:
    """Reject sensitive fields and optionally known credential values after decoding JSON."""
    if depth > 20:
        return True
    if isinstance(value, str):
        return any(secret and secret in value for secret in secrets)
    if isinstance(value, dict):
        for key, item in value.items():
            key_name = "".join(ch for ch in str(key).lower() if ch.isalnum())
            if key_name in {"accesstoken", "refreshtoken", "clientsecret", "authorization"}:
                return True
            if any(secret and secret in str(key) for secret in secrets):
                return True
            if _has_sensitive_keys(item, depth + 1, secrets=secrets):
                return True
    elif isinstance(value, list):
        return len(value) > 10000 or any(
            _has_sensitive_keys(item, depth + 1, secrets=secrets) for item in value
        )
    return False


def _fetch_protected_report_zip(
    client: httpx.Client,
    status: int,
    data: Any,
    *,
    expected_request_id: str | None = None,
    secrets: tuple[str, ...] = (),
    timeout: float = PROTECTED_REPORT_ZIP_TIMEOUT_SECONDS,
) -> tuple[int, Any]:
    """A provider-issued same-origin HTTPS URL; never forward the access token."""
    url = data.get("downloadURL") if isinstance(data, dict) else None
    if not isinstance(url, str) or not url or len(url) > 8192:
        raise TransportRejected("WALMART_REPORT_DOWNLOAD_URL_MISSING")
    try:
        parts = urlsplit(url)
        decoded = unquote(parts.path)
        if (
            parts.scheme != "https"
            or parts.netloc
            not in ("marketplace.walmartapis.com", "marketplace.walmartapis.com:443")
            or parts.fragment
            or not decoded.startswith("/v3/")
            or ".." in decoded
            or "//" in decoded
            or "\\" in decoded
            or any(ord(c) < 32 or ord(c) == 127 for c in url + decoded)
        ):
            raise ValueError
    except ValueError:
        raise TransportRejected("WALMART_REPORT_DOWNLOAD_HOST_DENIED") from None
    returned_id = data.get("requestId")
    if expected_request_id is not None and returned_id not in (None, expected_request_id):
        raise TransportRejected("WALMART_REPORT_REQUEST_MISMATCH")
    decoded_url = unquote(url)
    if any(secret and (secret in url or secret in decoded_url) for secret in secrets):
        raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
    if _has_sensitive_keys(data, secrets=secrets):
        raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
    with client.stream(
        "GET",
        url,
        headers={"Accept": "*/*", "WM_QOS.CORRELATION_ID": str(uuid4())},
        timeout=timeout,
    ) as download:
        if download.status_code != 200:
            raise TransportRejected("WALMART_REPORT_DOWNLOAD_FAILED")
        payload = _bounded_bytes(download, MAX_ZIP_RESPONSE_BYTES)
    if not payload.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        raise TransportRejected("WALMART_RESPONSE_INVALID")
    if _zip_contains_sensitive(payload, secrets):
        raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
    return status, {
        "content_type": "application/zip",
        "request_id": expected_request_id,
        "data_base64": base64.b64encode(payload).decode("ascii"),
    }


def _zip_contains_sensitive(payload: bytes, secrets: tuple[str, ...]) -> bool:
    """Inspect bounded ZIP members, not only compressed bytes, for credential echoes."""
    budget = {"bytes": 0, "entries": 0}
    return _zip_contains_sensitive_bounded(payload, secrets, depth=0, budget=budget)


def _zip_entry_count_before_open(payload: bytes) -> int:
    """Validate actual central-directory records before ZipFile allocates entries."""
    tail_size = min(len(payload), 65_535 + 22)
    tail_start = len(payload) - tail_size
    tail = payload[tail_start:]
    marker = tail.rfind(b"PK\x05\x06")
    if marker < 0 or marker + 22 > len(tail):
        raise TransportRejected("WALMART_RESPONSE_INVALID")
    eocd_offset = tail_start + marker
    comment_size = struct.unpack_from("<H", payload, eocd_offset + 20)[0]
    if eocd_offset + 22 + comment_size != len(payload):
        raise TransportRejected("WALMART_RESPONSE_INVALID")
    disk, central_disk, disk_entries, total_entries = struct.unpack_from(
        "<4H", payload, eocd_offset + 4
    )
    classic_size, classic_offset = struct.unpack_from("<II", payload, eocd_offset + 12)
    if disk != 0 or central_disk != 0:
        raise TransportRejected("WALMART_RESPONSE_INVALID")

    zip64 = (
        disk_entries == 0xFFFF
        or total_entries == 0xFFFF
        or classic_size == 0xFFFFFFFF
        or classic_offset == 0xFFFFFFFF
    )
    if not zip64:
        if disk_entries != total_entries:
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        expected_entries = total_entries
        directory_size = classic_size
        directory_offset = classic_offset
        directory_end = eocd_offset
    else:
        locator_offset = eocd_offset - 20
        if locator_offset < 0 or payload[locator_offset : locator_offset + 4] != b"PK\x06\x07":
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        locator_disk, zip64_offset, disk_count = struct.unpack_from(
            "<IQI", payload, locator_offset + 4
        )
        if locator_disk != 0 or disk_count != 1:
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        zip64_marker = b"PK\x06\x06"
        candidates = [zip64_offset, payload.rfind(zip64_marker, 0, locator_offset)]
        record_offset = -1
        for candidate in dict.fromkeys(candidates):
            if candidate < 0 or candidate + 56 > locator_offset:
                continue
            if not payload.startswith(zip64_marker, candidate):
                continue
            candidate_size = struct.unpack_from("<Q", payload, candidate + 4)[0]
            if candidate_size >= 44 and candidate + 12 + candidate_size == locator_offset:
                record_offset = candidate
                break
        if record_offset < 0:
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        zip64_disk, zip64_central_disk, disk_entries, expected_entries = struct.unpack_from(
            "<IIQQ", payload, record_offset + 16
        )
        directory_size, directory_offset = struct.unpack_from("<QQ", payload, record_offset + 40)
        if (
            zip64_disk != 0
            or zip64_central_disk != 0
            or disk_entries != expected_entries
            or (total_entries != 0xFFFF and total_entries != expected_entries)
            or (classic_size != 0xFFFFFFFF and classic_size != directory_size)
            or (classic_offset != 0xFFFFFFFF and classic_offset != directory_offset)
        ):
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        directory_end = record_offset

    if expected_entries > MAX_ZIP_ENTRIES_SCAN:
        raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
    if directory_size > MAX_ZIP_CENTRAL_DIRECTORY_SCAN_BYTES:
        raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
    directory_start = directory_end - directory_size
    if directory_start < 0 or directory_start < directory_offset:
        raise TransportRejected("WALMART_RESPONSE_INVALID")

    actual_entries = 0
    cursor = directory_start
    directory_limit = directory_start + directory_size
    while cursor < directory_limit:
        if directory_limit - cursor < 46 or payload[cursor : cursor + 4] != b"PK\x01\x02":
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        name_size, extra_size, comment_size = struct.unpack_from("<HHH", payload, cursor + 28)
        disk_start = struct.unpack_from("<H", payload, cursor + 34)[0]
        record_size = 46 + name_size + extra_size + comment_size
        if disk_start != 0 or cursor + record_size > directory_limit:
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        cursor += record_size
        actual_entries += 1
        if actual_entries > MAX_ZIP_ENTRIES_SCAN:
            raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
    if cursor != directory_limit or actual_entries != expected_entries:
        raise TransportRejected("WALMART_RESPONSE_INVALID")
    return actual_entries


def _zip_contains_sensitive_bounded(
    payload: bytes,
    secrets: tuple[str, ...],
    *,
    depth: int,
    budget: dict[str, int],
) -> bool:
    if _contains_sensitive_bytes(payload, secrets):
        return True
    if depth > MAX_ZIP_SCAN_DEPTH:
        raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
    entry_count = _zip_entry_count_before_open(payload)
    if entry_count > MAX_ZIP_ENTRIES_SCAN - budget["entries"]:
        raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
    budget["entries"] += entry_count
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = archive.infolist()
            if len(entries) != entry_count:
                raise TransportRejected("WALMART_RESPONSE_INVALID")
            for entry in entries:
                if _contains_sensitive_bytes(entry.filename.encode("utf-8"), secrets):
                    return True
                if entry.is_dir():
                    continue
                remaining = MAX_ZIP_UNCOMPRESSED_SCAN_BYTES - budget["bytes"]
                if entry.file_size > remaining:
                    raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
                with archive.open(entry) as member:
                    content = member.read(remaining + 1)
                if len(content) > remaining:
                    raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
                budget["bytes"] += len(content)
                if _contains_sensitive_bytes(content, secrets):
                    return True
                nested = io.BytesIO(content)
                if zipfile.is_zipfile(nested):
                    if depth >= MAX_ZIP_SCAN_DEPTH:
                        raise TransportRejected("WALMART_RESPONSE_TOO_LARGE")
                    if _zip_contains_sensitive_bounded(
                        content, secrets, depth=depth + 1, budget=budget
                    ):
                        return True
    except TransportRejected:
        raise
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error):
        raise TransportRejected("WALMART_RESPONSE_INVALID") from None
    return False


def _public_response(
    client: httpx.Client,
    response: httpx.Response,
    request: PreparedRequest,
    token: str,
    credentials: ClientCredentials,
) -> public_wire.WireResult:
    """Decode approved media and a bounded, same-origin provider-issued file URL."""
    assert request.wire is not None
    profile = request.wire
    status = response.status_code
    headers = public_wire.response_headers(profile, response.headers)
    secrets = (token, credentials.client_secret, credentials.client_id)
    if profile.get("provider_basic"):
        credentials_b64 = base64.b64encode(
            f"{credentials.client_id}:{credentials.client_secret}".encode()
        ).decode()
        secrets = (*secrets, credentials_b64)
    if any(secret and secret in value for secret in secrets for value in headers.values()):
        raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
    if status == 429:
        # Preserve the official throttle headers even if the response is HTML,
        # oversized, or contains an error body that must not be returned.
        return public_wire.WireResult(
            status, {"code": "WALMART_HTTP_429"}, headers, "application/json"
        )
    if not 200 <= status < 300:
        raw = _bounded_bytes(response, MAX_ERROR_RESPONSE_BYTES)
        if any(secret and secret.encode() in raw for secret in secrets):
            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            data = {"code": "WALMART_PROVIDER_ERROR"}
        if _has_sensitive_keys(data, secrets=secrets):
            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
        return public_wire.WireResult(status, data, headers, "application/json")
    if status == 202 and profile.get("pending_file") and request.response_kind == "file":
        # A pending download has no usable document, even if the provider
        # included a progress response. Never expose that body as a PDF.
        return public_wire.WireResult(status, None, headers, "application/json")
    if status == 204:
        if _bounded_bytes(response, profile["max_response_bytes"]):
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        return public_wire.WireResult(status, None, headers, "application/json")
    download = profile.get("download")
    if download is not None:
        if request.method != "GET" or request.response_kind != "file":
            raise TransportRejected("WALMART_DOWNLOAD_RULE_INVALID")
        link = _bounded_json(response, MAX_RESPONSE_BYTES)
        if not isinstance(link, dict) or _has_sensitive_keys(link):
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        # Keep the packaged report correlation guard on shared file contracts too.
        # Other file APIs need not use a report identifier.
        expected_id = request.query.get("requestId")
        if expected_id is not None and link.get("requestId") not in (None, expected_id):
            raise TransportRejected("WALMART_REPORT_REQUEST_MISMATCH")
        url = public_wire.download_url(link.get(download["url_field"]), download["path_prefix"])
        # A same-origin URL must not turn an authentication value into URL data.
        decoded_url = unquote(url)
        if any(secret and (secret in url or secret in decoded_url) for secret in secrets):
            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
        with client.stream(
            "GET",
            url,
            headers={"Accept": ", ".join(profile["response_media"])},
            timeout=PROTECTED_REPORT_ZIP_TIMEOUT_SECONDS,
        ) as fetched:
            if fetched.status_code == 429:
                throttled = public_wire.response_headers(profile, fetched.headers)
                if any(
                    secret and secret in value for secret in secrets for value in throttled.values()
                ):
                    raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
                return public_wire.WireResult(
                    429, {"code": "WALMART_HTTP_429"}, throttled, "application/json"
                )
            if fetched.status_code != 200:
                raise TransportRejected("WALMART_REPORT_DOWNLOAD_FAILED")
            media = fetched.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            raw = _bounded_bytes(fetched, profile["max_response_bytes"])
    else:
        media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        raw = _bounded_bytes(response, profile["max_response_bytes"])
    if media not in profile["response_media"]:
        raise TransportRejected("WALMART_RESPONSE_MEDIA_MISMATCH")
    if any(secret and secret.encode() in raw for secret in secrets):
        raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
    kind = request.response_kind
    if kind == "json":
        if media != "application/json" and not media.endswith("+json"):
            raise TransportRejected("WALMART_RESPONSE_MEDIA_MISMATCH")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            raise TransportRejected("WALMART_RESPONSE_INVALID") from None
        if _has_sensitive_keys(data, secrets=secrets):
            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
    elif kind == "xml":
        if media not in {"application/xml", "text/xml"} and not media.endswith("+xml"):
            raise TransportRejected("WALMART_RESPONSE_MEDIA_MISMATCH")
        data = public_wire.safe_xml(raw)
    elif kind == "text":
        if not media.startswith("text/"):
            raise TransportRejected("WALMART_RESPONSE_MEDIA_MISMATCH")
        data = raw.decode("utf-8")
    elif kind in {"file", "pdf", "zip"}:
        if kind == "pdf" and (media != "application/pdf" or not raw.startswith(b"%PDF")):
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        if kind == "zip" and (media != "application/zip" or not raw.startswith(b"PK")):
            raise TransportRejected("WALMART_RESPONSE_INVALID")
        # A report may arrive as a generic octet-stream after a signed metadata lookup.
        # Check before encoding or staging, with the same archive budget as legacy reports.
        archive = kind == "zip" or media in {"application/zip", "application/x-zip-compressed"}
        if archive or (kind == "file" and zipfile.is_zipfile(io.BytesIO(raw))):
            if _zip_contains_sensitive(raw, secrets):
                raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
        elif _contains_sensitive_bytes(raw, secrets):
            raise TransportRejected("WALMART_RESPONSE_SENSITIVE")
        data = {"content_type": media, "data_base64": base64.b64encode(raw).decode("ascii")}
    else:
        raise TransportRejected("WALMART_RESPONSE_MEDIA_MISMATCH")
    return public_wire.WireResult(status, data, headers, media)
