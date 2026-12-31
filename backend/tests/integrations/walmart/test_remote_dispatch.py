"""Offline tests for strict store mapping and checksum verification."""

from __future__ import annotations

import hashlib
import json

import pytest

from app.integrations.walmart.remote_dispatch import (
    DispatchRejected,
    collection_stores,
    verify_result,
)


def test_collection_scope(monkeypatch):
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_STORE_ID_MAP", '{"1":"HK2701","2":"CN2502"}')
    monkeypatch.setenv("SZZSBJ_WALMART_AUTO_APPROVAL_STORES", "CN2502")
    assert collection_stores() == {"CN2502"}


def test_verifies_manifest_hash_and_detects_tamper(tmp_path):
    path = tmp_path / "run-123456"
    path.mkdir()
    manifest = {
        "run_id": "run-123456",
        "status": "SUCCESS",
        "manifest_version": 2,
        "credential_files_read": 0,
        "auth_failed": False,
        "endpoints_requested": ["wfs_inventory"],
        "endpoints": {"wfs_inventory": {"status": "SUCCESS"}},
        "files": {},
    }
    raw = json.dumps(manifest).encode()
    (path / "manifest.json").write_bytes(raw)
    (path / "SHA256SUMS").write_text(
        hashlib.sha256(raw).hexdigest() + "  manifest.json\n", encoding="utf-8"
    )
    assert verify_result(path, run_id="run-123456")["files_verified"] == 1
    (path / "manifest.json").write_text('{"status": "failed"}')
    with pytest.raises(DispatchRejected, match="REMOTE_RESULT_VERIFICATION_FAILED"):
        verify_result(path, run_id="run-123456")


def test_path_traversal_denied(tmp_path):
    path = tmp_path / "run-123456"
    path.mkdir()
    (path / "manifest.json").write_text('{"run_id": "run-123456", "status": "success"}')
    (path / "SHA256SUMS").write_text("0" * 64 + "  ../outside\n")
    with pytest.raises(DispatchRejected, match="REMOTE_RESULT_VERIFICATION_FAILED"):
        verify_result(path, run_id="run-123456")


def test_missing_endpoint_result_denied(tmp_path):
    path = tmp_path / "run-123456"
    path.mkdir()
    manifest = {
        "run_id": "run-123456",
        "status": "SUCCESS",
        "manifest_version": 2,
        "credential_files_read": 0,
        "auth_failed": False,
        "endpoints_requested": ["wfs_inventory"],
        "endpoints": {},
        "files": {},
    }
    raw = json.dumps(manifest).encode()
    (path / "manifest.json").write_bytes(raw)
    (path / "SHA256SUMS").write_text(
        hashlib.sha256(raw).hexdigest() + "  manifest.json\\n", encoding="utf-8"
    )
    with pytest.raises(DispatchRejected, match="REMOTE_RESULT_VERIFICATION_FAILED"):
        verify_result(path, run_id="run-123456")
