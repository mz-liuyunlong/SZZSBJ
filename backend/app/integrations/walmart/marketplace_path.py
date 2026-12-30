"""Relative Marketplace path validation."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

from app.integrations.walmart.contracts import ContractError

_SEGMENT = re.compile(r"(?:[A-Za-z0-9._~-]|%[A-Fa-f0-9]{2})+")


def validate_path(path: Any) -> str:
    """Only relative Marketplace paths; no URL authority, traversal or token endpoint."""
    if not isinstance(path, str) or not path.startswith("/v3/") or len(path) > 8192:
        raise ContractError("WALMART_OPERATION_INVALID")
    segments = path[4:].split("/")
    for segment in segments:
        if not _SEGMENT.fullmatch(segment):
            raise ContractError("WALMART_OPERATION_INVALID")
        try:
            decoded = unquote(segment, encoding="utf-8", errors="strict")
        except UnicodeError:
            raise ContractError("WALMART_OPERATION_INVALID") from None
        if (
            decoded in (".", "..")
            or any(c in decoded for c in "/\\%?#")
            or any(ord(c) < 32 or ord(c) == 127 for c in decoded)
        ):
            raise ContractError("WALMART_OPERATION_INVALID")
    if unquote(segments[0]).casefold() == "token":
        raise ContractError("WALMART_OPERATION_INVALID")
    return path
