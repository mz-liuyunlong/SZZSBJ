"""Business-neutral wire profiles bound into independently approved signed contracts."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit

INLINE_EVENT_MAX = 4 * 1024 * 1024
INLINE_BODY_MAX = 2_800_000
INLINE_RESPONSE_MAX = 4 * 1024 * 1024
MAX_TRANSFER_BYTES = 64 * 1024 * 1024
MAX_STAGE_BYTES = 96 * 1024 * 1024
REQUEST_MEDIA = frozenset(
    {
        "application/json",
        "application/xml",
        "text/xml",
        "application/x-www-form-urlencoded",
        "multipart/form-data",
        "application/octet-stream",
        "text/plain",
        "text/csv",
        "application/zip",
    }
)
RESPONSE_KINDS = frozenset({"json", "pdf", "zip", "xml", "text", "file"})
_XML = frozenset({"application/xml", "text/xml"})
_HEADER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_MEDIA = re.compile(r"[a-z0-9][a-z0-9.+-]{0,79}/[a-z0-9][a-z0-9.+-]{0,119}")
_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,127}")
_PATH = re.compile(r"/v[1-9][0-9]{0,2}(?:/[A-Za-z0-9_.~%-]+)+")
_GROUP = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}")
IDENTITY_HEADERS = frozenset({"wm_partner_id", "wm.tenant_id", "wm_consumer.channel.type"})
GENERATED_HEADERS = frozenset(
    {"wm_sec.access_token", "wm_qos.correlation_id", "wm_svc.name", "wm_market"}
)
_RESERVED = GENERATED_HEADERS | {
    "authorization",
    "proxy-authorization",
    "host",
    "cookie",
    "set-cookie",
    "connection",
    "proxy-connection",
    "transfer-encoding",
    "content-length",
    "content-type",
    "content-encoding",
    "accept",
    "accept-encoding",
    "upgrade",
    "te",
    "trailer",
    "expect",
    "forwarded",
    "wm_consumer.id",
    "location",
}
RATE_HEADERS = frozenset(
    {
        "x-current-token-count",
        "x-next-replenishment-time",
        "x-next-replenish-time",
        "retry-after",
        "wm_qos.correlation_id",
    }
)


class WireRejected(ValueError):
    """Stable failure code without request or file content."""


def validate_public_path(path: str) -> str:
    if not isinstance(path, str) or len(path) > 8192 or not _PATH.fullmatch(path):
        raise WireRejected("WALMART_PATH_INVALID")
    for index, segment in enumerate(path.split("/")[2:]):
        try:
            value = unquote(segment, encoding="utf-8", errors="strict")
        except UnicodeError:
            raise WireRejected("WALMART_PATH_INVALID") from None
        if (
            value in (".", "..")
            or any(c in value for c in "/\\%?#")
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or index == 0
            and value.casefold() in {"token", "oauth", "auth", "authentication"}
        ):
            raise WireRejected("WALMART_PATH_INVALID")
    return path


def header_name(name: Any) -> str:
    if not isinstance(name, str) or not _HEADER.fullmatch(name):
        raise WireRejected("WALMART_HEADER_NOT_ALLOWED")
    lower = name.lower()
    normalized = re.sub(r"[^a-z0-9]", "", lower)
    if (
        lower in _RESERVED
        or lower.startswith(("x-forwarded-", "proxy-", "wm_sec.", "sec-"))
        or any(word in normalized for word in ("secret", "token", "password", "authorization"))
        or normalized in {"apikey", "clientid", "credential", "signature"}
    ):
        raise WireRejected("WALMART_HEADER_NOT_ALLOWED")
    return lower


def header_value(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 2048
        or not value.isascii()
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise WireRejected("WALMART_HEADER_INVALID")
    return value


def media_type(value: Any) -> str:
    if not isinstance(value, str) or not _MEDIA.fullmatch(value):
        raise WireRejected("WALMART_MEDIA_TYPE_UNSUPPORTED")
    return value


def _integer(value: Any, lower: int, upper: int) -> bool:
    return type(value) is int and lower <= value <= upper


def _scalar(value: Any) -> bool:
    return type(value) in (str, int, float, bool)


def validate_profile(profile: Any) -> None:
    """The independent policy digest binds every wire field."""
    if not isinstance(profile, dict) or set(profile) - {
        "response_media",
        "response_headers",
        "max_request_bytes",
        "max_response_bytes",
        "rate_rules",
        "store_headers",
        "provider_basic",
        "pending_file",
        "lowercase_market",
        "identity_sha256",
        "return_write_response",
        "download",
        "read_semantic_post",
        "large_transfer",
    }:
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    media = profile.get("response_media")
    if not isinstance(media, list) or not 1 <= len(media) <= 8:
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    if len({media_type(value) for value in media}) != len(media):
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    headers = profile.get("response_headers", [])
    if not isinstance(headers, list) or len(headers) > 24:
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    if len({header_name(value) for value in headers}) != len(headers):
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    large = profile.get("large_transfer", False)
    request_max = MAX_TRANSFER_BYTES if large is True else INLINE_BODY_MAX
    response_max = MAX_TRANSFER_BYTES if large is True else INLINE_RESPONSE_MAX
    if not _integer(profile.get("max_request_bytes"), 0, request_max):
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    if not _integer(profile.get("max_response_bytes"), 1, response_max):
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    for flag in (
        "return_write_response",
        "read_semantic_post",
        "large_transfer",
        "provider_basic",
        "pending_file",
        "lowercase_market",
    ):
        if type(profile.get(flag, False)) is not bool:
            raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    bindings = profile.get("identity_sha256", {})
    if (
        not isinstance(bindings, dict)
        or len(bindings) > 200
        or ("identity_sha256" in profile and "store_headers" in profile)
        or any(
            not isinstance(store, str)
            or not re.fullmatch(r"(?:CN|HK)[0-9]{4}", store)
            or not isinstance(pin, str)
            or not re.fullmatch(r"[0-9a-f]{64}", pin)
            for store, pin in bindings.items()
        )
    ):
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    stores = profile.get("store_headers", {})
    if not isinstance(stores, dict) or len(stores) > 200:
        raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
    for store, values in stores.items():
        if (
            not isinstance(store, str)
            or not re.fullmatch(r"(?:HK|CN)[0-9]{4}", store)
            or not isinstance(values, dict)
            or not set(values) <= IDENTITY_HEADERS
        ):
            raise WireRejected("WALMART_WIRE_PROFILE_INVALID")
        for value in values.values():
            header_value(value)
    rules = profile.get("rate_rules")
    if not isinstance(rules, list) or not 1 <= len(rules) <= 32:
        raise WireRejected("WALMART_RATE_RULE_REQUIRED")
    for rule in rules:
        _validate_rule(rule, request_max)
    download = profile.get("download")
    if download is not None:
        if (
            not isinstance(download, dict)
            or set(download) != {"url_field", "path_prefix"}
            or not isinstance(download["url_field"], str)
            or not _HEADER.fullmatch(download["url_field"])
            or not isinstance(download["path_prefix"], str)
            or not download["path_prefix"].endswith("/")
        ):
            raise WireRejected("WALMART_DOWNLOAD_RULE_INVALID")
        validate_public_path(download["path_prefix"] + "placeholder")


def _validate_rule(rule: Any, request_max: int) -> None:
    if not isinstance(rule, dict) or set(rule) - {
        "group",
        "limit",
        "window_ms",
        "match",
        "query_present",
        "max_request_bytes",
    }:
        raise WireRejected("WALMART_RATE_RULE_INVALID")
    if (
        not isinstance(rule.get("group"), str)
        or not _GROUP.fullmatch(rule["group"])
        or not _integer(rule.get("limit"), 1, 1_000_000)
        or not _integer(rule.get("window_ms"), 1000, 86_400_000)
        or rule.get("query_present") is not None
        and type(rule["query_present"]) is not bool
    ):
        raise WireRejected("WALMART_RATE_RULE_INVALID")
    match = rule.get("match", {})
    if not isinstance(match, dict) or len(match) > 16:
        raise WireRejected("WALMART_RATE_RULE_INVALID")
    for name, value in match.items():
        if not isinstance(name, str) or not _HEADER.fullmatch(name):
            raise WireRejected("WALMART_RATE_RULE_INVALID")
        if value is not None and not _scalar(value):
            raise WireRejected("WALMART_RATE_RULE_INVALID")
    cap = rule.get("max_request_bytes")
    if cap is not None and not _integer(cap, 0, request_max):
        raise WireRejected("WALMART_RATE_RULE_INVALID")


def selected_rules(profile: Mapping[str, Any], query: Mapping[str, Any]) -> list[dict[str, Any]]:
    validate_profile(profile)
    return _select_rate_rules(profile["rate_rules"], query)


def validate_rate_rules(rules: Any) -> None:
    """Check signed packaged limits before selecting a request variant."""
    if not isinstance(rules, list) or not 1 <= len(rules) <= 32:
        raise WireRejected("WALMART_RATE_RULE_REQUIRED")
    for rule in rules:
        _validate_rule(rule, INLINE_BODY_MAX)


def selected_rate_rules(rules: Any, query: Mapping[str, Any]) -> list[dict[str, Any]]:
    validate_rate_rules(rules)
    return _select_rate_rules(rules, query)


def _select_rate_rules(
    rules: list[dict[str, Any]], query: Mapping[str, Any]
) -> list[dict[str, Any]]:
    if not isinstance(query, Mapping):
        raise WireRejected("WALMART_RATE_RULE_INVALID")
    groups: dict[str, dict[str, Any]] = {}
    for rule in rules:
        present = rule.get("query_present")
        if present is not None and bool(query) != present:
            continue
        if any(query.get(name) != value for name, value in rule.get("match", {}).items()):
            continue
        group = rule["group"]
        if group in groups:
            raise WireRejected("WALMART_RATE_RULE_AMBIGUOUS")
        groups[group] = rule
    if not groups:
        raise WireRejected("WALMART_RATE_RULE_REQUIRED")
    return [groups[key] for key in sorted(groups)]


def body_limit(profile: Mapping[str, Any], query: Mapping[str, Any]) -> int:
    return min(
        [profile["max_request_bytes"]]
        + [
            rule["max_request_bytes"]
            for rule in selected_rules(profile, query)
            if "max_request_bytes" in rule
        ]
    )


def identity_digest(store: str, values: Mapping[str, str]) -> str:
    return hashlib.sha256(json_bytes([store, dict(values)])).hexdigest()


def validate_store_headers(
    profile: Mapping[str, Any],
    headers: Mapping[str, str],
    store: str,
    query: Mapping[str, Any] | None = None,
) -> None:
    supplied = {
        name.lower(): value for name, value in headers.items() if name.lower() in IDENTITY_HEADERS
    }
    if "identity_sha256" in profile:
        for name in ("loggedinuser", "wm_audit.origin_source"):
            if name in headers:
                supplied[name] = headers[name]
        if query and "partnerId" in query:
            supplied["partnerId"] = query["partnerId"]
        if not supplied or identity_digest(store, supplied) != profile["identity_sha256"].get(
            store
        ):
            raise WireRejected("WALMART_HEADER_STORE_MISMATCH")
        return
    if supplied != profile.get("store_headers", {}).get(store, {}):
        raise WireRejected("WALMART_HEADER_STORE_MISMATCH")


def json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise WireRejected("WALMART_BODY_INVALID") from None


def file_part(value: Any, limit: int = INLINE_BODY_MAX) -> tuple[str, bytes, str]:
    if not isinstance(value, dict) or set(value) != {"filename", "content_type", "data_base64"}:
        raise WireRejected("WALMART_FILE_INVALID")
    name, encoded = value["filename"], value["data_base64"]
    if (
        not isinstance(name, str)
        or not _FILENAME.fullmatch(name)
        or name in (".", "..")
        or not isinstance(encoded, str)
        or len(encoded) > (limit + 2) // 3 * 4
    ):
        raise WireRejected("WALMART_FILE_INVALID")
    kind = media_type(value["content_type"])
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise WireRejected("WALMART_FILE_INVALID") from None
    if len(raw) > limit or base64.b64encode(raw).decode("ascii") != encoded:
        raise WireRejected("WALMART_FILE_INVALID")
    if kind in _XML:
        safe_xml(raw)
    return name, raw, kind


def safe_xml(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
        if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, flags=re.IGNORECASE):
            raise ValueError
        root = ET.fromstring(text)
        for element in root.iter():
            tag = re.sub(r"[^a-z0-9]", "", str(element.tag).lower().split("}")[-1])
            if tag in {"accesstoken", "refreshtoken", "clientsecret", "password", "authorization"}:
                raise ValueError
    except (ET.ParseError, UnicodeError, ValueError):
        raise WireRejected("WALMART_XML_INVALID") from None
    return text


def _form_value(value: Any) -> str:
    if not _scalar(value):
        raise WireRejected("WALMART_FORM_INVALID")
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _form_pairs(body: Any) -> list[tuple[str, str]]:
    if not isinstance(body, dict) or len(body) > 80:
        raise WireRejected("WALMART_FORM_INVALID")
    pairs = []
    for name, value in sorted(body.items()):
        if not _HEADER.fullmatch(name):
            raise WireRejected("WALMART_FORM_INVALID")
        for item in value if isinstance(value, list) else [value]:
            pairs.append((name, _form_value(item)))
            if len(pairs) > 1000:
                raise WireRejected("WALMART_FORM_INVALID")
    return pairs


def encode_body(body: Any, content_type: str, limit: int) -> tuple[dict[str, Any], dict[str, str]]:
    """Encode signed values only. Files are bytes, not local paths or URLs."""
    if body is None:
        return {}, {}
    if content_type == "application/json":
        raw = json_bytes(body)
    elif content_type in _XML:
        if not isinstance(body, str):
            raise WireRejected("WALMART_XML_INVALID")
        raw = body.encode("utf-8")
        safe_xml(raw)
    elif content_type == "application/x-www-form-urlencoded":
        raw = urlencode(_form_pairs(body)).encode("ascii")
    elif content_type == "multipart/form-data":
        if not isinstance(body, dict) or not body or len(body) > 80:
            raise WireRejected("WALMART_FILE_INVALID")
        files = []
        total = 0
        for name, value in sorted(body.items()):
            if not _HEADER.fullmatch(name):
                raise WireRejected("WALMART_FORM_INVALID")
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict):
                    part = file_part(item, limit)
                    total += len(part[1]) + 1024
                else:
                    field = _form_value(item)
                    part = (None, field)
                    total += len(field.encode("utf-8")) + 1024
                files.append((name, part))
                if len(files) > 1000 or total > limit:
                    raise WireRejected("WALMART_REQUEST_TOO_LARGE")
        return {"files": files}, {}
    elif content_type in {"application/octet-stream", "application/zip"}:
        _, raw, kind = file_part(body, limit)
        if kind != content_type:
            raise WireRejected("WALMART_MEDIA_TYPE_UNSUPPORTED")
    elif content_type in {"text/plain", "text/csv"} and isinstance(body, str):
        raw = body.encode("utf-8")
    else:
        raise WireRejected("WALMART_MEDIA_TYPE_UNSUPPORTED")
    if len(raw) > limit:
        raise WireRejected("WALMART_REQUEST_TOO_LARGE")
    return {"content": raw}, {"Content-Type": content_type}


def response_headers(profile: Mapping[str, Any], raw: Mapping[str, str]) -> dict[str, str]:
    allowed = RATE_HEADERS | {header_name(name) for name in profile.get("response_headers", [])}
    # SCF serializes a regular dict, while the provider uses case-insensitive headers.
    raw = {name.lower(): value for name, value in raw.items() if isinstance(name, str)}
    result = {}
    for name in allowed:
        value = raw.get(name)
        if value is not None:
            try:
                result[name] = header_value(value)
            except WireRejected:
                continue
    return result


def download_url(value: Any, prefix: str) -> str:
    if not isinstance(value, str) or len(value) > 8192:
        raise WireRejected("WALMART_DOWNLOAD_URL_DENIED")
    try:
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or parts.netloc
            not in {"marketplace.walmartapis.com", "marketplace.walmartapis.com:443"}
            or parts.fragment
            or not parts.path.startswith(prefix)
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise ValueError
        validate_public_path(parts.path)
    except ValueError:
        raise WireRejected("WALMART_DOWNLOAD_URL_DENIED") from None
    return value


@dataclass(frozen=True)
class WireResult:
    status: int
    data: Any
    headers: dict[str, str]
    content_type: str
