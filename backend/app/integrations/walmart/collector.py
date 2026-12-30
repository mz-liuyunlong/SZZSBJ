"""Shared V3 response validation and redaction. No transport."""

from __future__ import annotations

import re
from typing import Any

SECRET_PATTERNS = (
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
    re.compile(
        r"(access_token|client_secret|client_id|secret|token|password)\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{8,}",
        re.IGNORECASE,
    ),
    re.compile(r"WM_SEC\.ACCESS_TOKEN\s*[:=]\s*\S+", re.IGNORECASE),
)


class CollectorError(RuntimeError):
    """Stable failure code without remote payload or credential content."""


def _total_count(payload: Any) -> int | None:
    headers = payload.get("headers") if isinstance(payload, dict) else None
    value = headers.get("totalCount") if isinstance(headers, dict) else None
    if value is None:
        return None
    if isinstance(value, bool):
        raise CollectorError("WALMART_TOTAL_COUNT_INVALID")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise CollectorError("WALMART_TOTAL_COUNT_INVALID") from None
    if result < 0:
        raise CollectorError("WALMART_TOTAL_COUNT_INVALID")
    return result


def _sanitize_text(value: str) -> tuple[str, int]:
    hits = 0
    for pattern in SECRET_PATTERNS:
        value, count = pattern.subn("[REDACTED]", value)
        hits += count
    return value, hits


def _sanitize(value: Any, *, depth: int = 0) -> tuple[Any, int]:
    if depth > 20:
        raise CollectorError("WALMART_RESPONSE_DEPTH_EXCEEDED")
    hits = 0
    if isinstance(value, str):
        return _sanitize_text(value)
    if isinstance(value, list):
        if len(value) > 100_000:
            raise CollectorError("WALMART_RESPONSE_TOO_LARGE")
        output = []
        for item in value:
            safe, count = _sanitize(item, depth=depth + 1)
            output.append(safe)
            hits += count
        return output, hits
    if isinstance(value, dict):
        output = {}
        for key, item in value.items():
            normalized = "".join(ch for ch in str(key).lower() if ch.isalnum())
            if normalized in {
                "accesstoken",
                "refreshtoken",
                "clientsecret",
                "clientid",
                "authorization",
                "secretkey",
                "password",
            }:
                output[str(key)] = "[REDACTED]"
                hits += 1
                continue
            safe, count = _sanitize(item, depth=depth + 1)
            output[str(key)] = safe
            hits += count
        return output, hits
    return value, 0
