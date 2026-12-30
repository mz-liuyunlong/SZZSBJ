"""Optional bounded data plane for signed public transfers.

Never provisions infrastructure or uses authorization/rate-limit storage.
An independent owner must approve an existing isolated, TLS-protected data
endpoint, with per-role/per-store Redis ACLs, no eviction and bounded capacity.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

from app.integrations.walmart.public_wire import MAX_STAGE_BYTES, json_bytes

APPROVED_ENV = "SZZSBJ_WALMART_FILE_STAGE_APPROVED"
REDIS_ENV = "SZZSBJ_WALMART_FILE_STAGE_REDIS_URL"
CHUNK_BYTES = 1024 * 1024
TTL_SECONDS = 900
IO_SECONDS = 25
MARKER = "__walmart_stage_v1__"
_PREFIX = "walmart:file-stage:v1:"
_STORE = re.compile(r"(?:HK|CN)[0-9]{4}")
_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ROLES = {
    "main": (frozenset({"download"}), frozenset({"upload"})),
    "owner": (frozenset({"upload"}), frozenset()),
    "executor": (frozenset({"upload"}), frozenset({"download"})),
}


class StageRejected(ValueError):
    """Stable failure code; never disclose data or credentials."""


def _base(store: str, direction: str, request_id: str) -> str:
    if (
        not isinstance(store, str)
        or not _STORE.fullmatch(store)
        or direction not in {"upload", "download"}
        or not isinstance(request_id, str)
        or not _ID.fullmatch(request_id)
    ):
        raise StageRejected("WALMART_FILE_STAGE_SCOPE_INVALID")
    return f"{_PREFIX}{store}:{direction}:{request_id}:"


def validate_reference(value: Any, request_id: str, limit: int = MAX_STAGE_BYTES) -> None:
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "request_id", "size", "sha256"}
        or type(value["schema"]) is not int
        or value["schema"] != 1
        or not isinstance(request_id, str)
        or not _ID.fullmatch(request_id)
        or value["request_id"] != request_id
        or type(value["size"]) is not int
        or not 1 <= value["size"] <= min(limit, MAX_STAGE_BYTES)
        or not isinstance(value["sha256"], str)
        or not _DIGEST.fullmatch(value["sha256"])
    ):
        raise StageRejected("WALMART_FILE_STAGE_REFERENCE_INVALID")


def staged_profile(profile: Any) -> bool:
    return isinstance(profile, Mapping) and profile.get("large_transfer") is True


class RedisFileStage:
    """Write-once chunks; expiring incomplete and completed transfers.

    The storage owner must enforce permissions outside the application. A
    timeout/partial write cannot be resumed under the same request ID.
    """

    def __init__(self, client: Any, *, role: str, bound_store: str | None = None) -> None:
        if (
            role not in _ROLES
            or role == "executor"
            and bound_store is None
            or bound_store is not None
            and not _STORE.fullmatch(bound_store)
        ):
            raise StageRejected("WALMART_FILE_STAGE_SCOPE_INVALID")
        self._client = client
        self._read, self._write = _ROLES[role]
        self._bound_store = bound_store

    def _scope(self, store: str, direction: str, request_id: str, *, write: bool) -> str:
        base = _base(store, direction, request_id)
        if (
            self._bound_store is not None
            and store != self._bound_store
            or direction not in (self._write if write else self._read)
        ):
            raise StageRejected("WALMART_FILE_STAGE_SCOPE_INVALID")
        return base

    @staticmethod
    def _deadline(start: float) -> None:
        if time.monotonic() - start > IO_SECONDS:
            raise StageRejected("WALMART_FILE_STAGE_TIMEOUT")

    def put(self, store: str, direction: str, request_id: str, raw: bytes) -> dict[str, Any]:
        base = self._scope(store, direction, request_id, write=True)
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_STAGE_BYTES:
            raise StageRejected("WALMART_FILE_STAGE_TOO_LARGE")
        start = time.monotonic()
        try:
            for index, offset in enumerate(range(0, len(raw), CHUNK_BYTES)):
                self._deadline(start)
                if (
                    self._client.set(
                        base + str(index),
                        raw[offset : offset + CHUNK_BYTES],
                        nx=True,
                        ex=TTL_SECONDS,
                    )
                    is not True
                ):
                    raise StageRejected("WALMART_FILE_STAGE_COLLISION")
            self._deadline(start)
        except StageRejected:
            raise
        except Exception:
            raise StageRejected("WALMART_FILE_STAGE_UNAVAILABLE") from None
        return {
            "schema": 1,
            "request_id": request_id,
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    def get(
        self,
        store: str,
        direction: str,
        request_id: str,
        reference: Any,
        *,
        limit: int = MAX_STAGE_BYTES,
    ) -> bytes:
        base = self._scope(store, direction, request_id, write=False)
        validate_reference(reference, request_id, limit)
        size = reference["size"]
        start = time.monotonic()
        result = bytearray()
        digest = hashlib.sha256()
        try:
            for index, offset in enumerate(range(0, size, CHUNK_BYTES)):
                self._deadline(start)
                data = self._client.get(base + str(index))
                if not isinstance(data, bytes) or len(data) != min(CHUNK_BYTES, size - offset):
                    raise StageRejected("WALMART_FILE_STAGE_INCOMPLETE")
                digest.update(data)
                result.extend(data)
            self._deadline(start)
        except StageRejected:
            raise
        except Exception:
            raise StageRejected("WALMART_FILE_STAGE_UNAVAILABLE") from None
        if digest.hexdigest() != reference["sha256"]:
            raise StageRejected("WALMART_FILE_STAGE_DIGEST_MISMATCH")
        return bytes(result)

    def put_json(self, store: str, direction: str, request_id: str, value: Any) -> dict[str, Any]:
        return self.put(store, direction, request_id, json_bytes(value))

    def get_json(
        self,
        store: str,
        direction: str,
        request_id: str,
        reference: Any,
        *,
        limit: int = MAX_STAGE_BYTES,
    ) -> Any:
        raw = self.get(store, direction, request_id, reference, limit=limit)

        def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        def invalid_constant(_: str) -> Any:
            raise ValueError

        try:
            return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
        except (ValueError, UnicodeError):
            raise StageRejected("WALMART_FILE_STAGE_JSON_INVALID") from None

    def close(self) -> None:
        self._client.close()


def resolve_body(event: Mapping[str, Any], profile: Any, stage: RedisFileStage | None) -> Any:
    body = event.get("body")
    if not staged_profile(profile):
        return body
    if stage is None:
        raise StageRejected("WALMART_FILE_STAGE_REQUIRED")
    if body is None:
        return None
    if not isinstance(body, dict) or set(body) != {MARKER}:
        raise StageRejected("WALMART_FILE_STAGE_REFERENCE_INVALID")
    reference = body[MARKER]
    return stage.get_json(event["store_code"], "upload", event["auth"]["request_id"], reference)


def stage_from_env(
    env: Mapping[str, str], *, role: str, bound_store: str | None = None
) -> RedisFileStage | None:
    """Default off; reject reuse of configured Walmart control endpoints."""
    url = env.get(REDIS_ENV, "")
    approved = env.get(APPROVED_ENV, "")
    if not url and approved in {"", "0"}:
        return None
    try:
        parts = urlsplit(url)
        if (
            approved != "1"
            or parts.scheme != "rediss"
            or not parts.hostname
            or not parts.username
            or parts.username == "default"
            or not parts.password
            or parts.path not in {"", "/0"}
            or parts.query
            or parts.fragment
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
            or parts.port == 0
        ):
            raise ValueError
        for name, value in env.items():
            if name == REDIS_ENV or not name.endswith("REDIS_URL"):
                continue
            other = urlsplit(value)
            if (other.hostname, other.port or 6379) == (parts.hostname, parts.port or 6379):
                raise ValueError
        import redis

        client = redis.Redis.from_url(
            url,
            ssl_cert_reqs="required",
            ssl_check_hostname=True,
            socket_connect_timeout=3,
            socket_timeout=3,
            decode_responses=False,
        )
        return RedisFileStage(client, role=role, bound_store=bound_store)
    except Exception:
        raise StageRejected("WALMART_FILE_STAGE_CONFIG_INVALID") from None


@contextmanager
def required_stage(*, role: str, bound_store: str | None = None) -> Iterator[RedisFileStage]:
    stage = stage_from_env(os.environ, role=role, bound_store=bound_store)
    if stage is None:
        raise StageRejected("WALMART_FILE_STAGE_REQUIRED")
    try:
        yield stage
    finally:
        stage.close()


def read_event_body(event: Mapping[str, Any], profile: Any, *, role: str) -> Any:
    if not staged_profile(profile):
        return event.get("body")
    with required_stage(role=role, bound_store=event["store_code"]) as stage:
        return resolve_body(event, profile, stage)


def write_event_body(*, store: str, request_id: str, body: Any, profile: Any) -> Any:
    if not staged_profile(profile):
        return body
    with required_stage(role="main", bound_store=store) as stage:
        if body is None:
            return None
        return {MARKER: stage.put_json(store, "upload", request_id, body)}


def write_response(store: str, request_id: str, data: Any) -> dict[str, Any]:
    with required_stage(role="executor", bound_store=store) as stage:
        return {MARKER: stage.put_json(store, "download", request_id, data)}


def read_response(store: str, request_id: str, data: Any) -> Any:
    if not isinstance(data, dict) or set(data) != {MARKER}:
        raise StageRejected("WALMART_FILE_STAGE_REFERENCE_INVALID")
    with required_stage(role="main", bound_store=store) as stage:
        return stage.get_json(store, "download", request_id, data[MARKER])


def probe_upload(store: str, request_id: str, *, executor: bool) -> None:
    """Write once before approval. The executor independently rechecks the same marker."""
    _probe_upload(store, request_id, "executor" if executor else "main")


def verify_owner_upload(store: str, request_id: str, expected_user: str | None) -> None:
    """Only the owner identity pinned by the independent enrollment supervisor may attest."""
    actual = urlsplit(os.environ.get(REDIS_ENV, "")).username
    if not expected_user or actual != expected_user:
        raise StageRejected("WALMART_FILE_STAGE_CONFIG_INVALID")
    _probe_upload(store, request_id, "owner")


def _probe_upload(store: str, request_id: str, role: str) -> None:
    marker = f"v3-stage-check:{store}:{request_id}".encode("ascii")
    with required_stage(role=role, bound_store=store) as stage:
        if role == "main":
            stage.put(store, "upload", request_id, marker)
            return
        reference = dict(
            schema=1,
            request_id=request_id,
            size=len(marker),
            sha256=hashlib.sha256(marker).hexdigest(),
        )
        stage.get(store, "upload", request_id, reference, limit=len(marker))
