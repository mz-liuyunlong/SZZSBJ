"""Strict, independent dynamic identity mapping for remote collection."""

from __future__ import annotations

from app.core.api import ApiError, ErrorCode
from app.integrations.walmart.gateway import GatewayError, reviewed_store_id_map


def remote_store_mapping() -> dict[str, str]:
    """Map persisted store ID to store code; do not depend on legacy SCF read keys."""
    try:
        mapping = reviewed_store_id_map()
    except (GatewayError, ValueError, TypeError):
        mapping = None
    if (
        not isinstance(mapping, dict)
        or not mapping
        or any(
            not isinstance(store_id, str) or not store_id.isdecimal() or not isinstance(code, str)
            for store_id, code in mapping.items()
        )
        or len(set(mapping.values())) != len(mapping)
    ):
        raise ApiError(code="REMOTE_STORE_MAPPING_INVALID", status_code=503)
    return mapping


def remote_store_code_for(store_id: str) -> str:
    mapping = remote_store_mapping()
    if store_id not in mapping:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    return mapping[store_id]
