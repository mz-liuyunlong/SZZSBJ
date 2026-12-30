"""Shared collection scope and offline archive verification."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


def collection_stores() -> frozenset[str]:
    from app.integrations.walmart.gateway import GatewayError, active_store_id_map

    try:
        return frozenset(active_store_id_map().values())
    except GatewayError:
        return frozenset()


RUN_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{8,80}$")
ALLOWED_KEYS = frozenset(
    {"wfs_inventory", "inbound_shipments", "inbound_shipment_items", "inventory_log"}
)


class DispatchRejected(RuntimeError):
    """Stable, non-sensitive rejection reason."""


def verify_result(run_dir: Path, *, run_id: str) -> dict[str, Any]:
    """Validate manifest and SHA256SUMS before any downstream use."""
    if not RUN_PATTERN.fullmatch(run_id):
        raise DispatchRejected("REMOTE_RUN_INVALID")
    if not run_dir.is_dir() or run_dir.is_symlink():
        raise DispatchRejected("REMOTE_RESULT_MISSING")
    manifest_path = run_dir / "manifest.json"
    checksum_path = run_dir / "SHA256SUMS"
    if not manifest_path.is_file() or not checksum_path.is_file():
        raise DispatchRejected("REMOTE_RESULT_INCOMPLETE")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("status") != "SUCCESS":
            raise ValueError
        if manifest.get("run_id") != run_id:
            raise ValueError
        lines = checksum_path.read_text(encoding="utf-8").splitlines()
        if not lines or len(lines) > 1000:
            raise ValueError
        checked = set()
        for line in lines:
            matched = re.fullmatch(r"([a-f0-9]{64})  ([a-zA-Z0-9_./-]+)", line)
            if matched is None:
                raise ValueError
            digest, name = matched.groups()
            rel = Path(name)
            if rel.is_absolute() or ".." in rel.parts or name in checked:
                raise ValueError
            target = run_dir / rel
            if not target.is_file() or target.is_symlink():
                raise ValueError
            if target.stat().st_size > 50 * 1024 * 1024:
                raise ValueError
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise ValueError
            checked.add(name)
        if "manifest.json" not in checked:
            raise ValueError
        if manifest.get("manifest_version") != 2:
            raise ValueError
        if manifest.get("credential_files_read") != 0 or manifest.get("auth_failed") is not False:
            raise ValueError
        requested = manifest.get("endpoints_requested")
        outcomes = manifest.get("endpoints")
        files = manifest.get("files")
        if (
            not isinstance(requested, list)
            or not requested
            or len(set(requested)) != len(requested)
        ):
            raise ValueError
        if not set(requested) <= ALLOWED_KEYS or not isinstance(outcomes, dict):
            raise ValueError
        if set(outcomes) != set(requested) or not isinstance(files, dict):
            raise ValueError
        if any(
            not isinstance(outcomes[key], dict) or outcomes[key].get("status") != "SUCCESS"
            for key in requested
        ):
            raise ValueError
        expected_hashes = {name: digest for digest, name in (line.split("  ", 1) for line in lines)}
        for name, info in files.items():
            if (
                not isinstance(name, str)
                or name not in checked
                or not isinstance(info, dict)
                or expected_hashes[name] != info.get("sha256")
            ):
                raise ValueError
        return {"status": "verified", "run_id": run_id, "files_verified": len(checked)}
    except (OSError, UnicodeError, ValueError):
        raise DispatchRejected("REMOTE_RESULT_VERIFICATION_FAILED") from None
