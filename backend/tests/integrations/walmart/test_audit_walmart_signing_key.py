"""Metadata-only checks with synthetic files; no real private keys."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts.audit_walmart_signing_key import audit_key


def audit(path: Path) -> tuple[str, ...]:
    return audit_key(path, owner_uid=os.getuid(), group_gid=os.getgid())


@pytest.mark.parametrize("mode", [0o400, 0o440, 0o600, 0o640])
def test_restrictive_permissions(tmp_path: Path, mode: int) -> None:
    key = tmp_path / "synthetic.pem"
    key.write_bytes(b"not a real private key")
    key.chmod(mode)
    assert audit(key) == ()


@pytest.mark.parametrize("mode", [0o000, 0o644, 0o660, 0o700, 0o4640])
def test_insecure_or_unusable_permissions(tmp_path: Path, mode: int) -> None:
    key = tmp_path / "synthetic.pem"
    key.write_bytes(b"synthetic")
    key.chmod(mode)
    assert audit(key) == ("KEY_MODE_INVALID",)


def test_reject_links(tmp_path: Path) -> None:
    key = tmp_path / "synthetic.pem"
    key.write_bytes(b"synthetic")
    key.chmod(0o600)
    link = tmp_path / "symlink.pem"
    link.symlink_to(key)
    assert audit(link) == ("KEY_NOT_REGULAR_FILE",)
    os.link(key, tmp_path / "hardlink.pem")
    assert audit(key) == ("KEY_LINK_COUNT_INVALID",)


def test_invalid_metadata(tmp_path: Path) -> None:
    key = tmp_path / "synthetic.pem"
    assert audit(key) == ("KEY_METADATA_UNAVAILABLE",)
    assert audit(tmp_path) == ("KEY_NOT_REGULAR_FILE",)
    key.touch(mode=0o600)
    assert audit(key) == ("KEY_SIZE_INVALID",)
    key.write_bytes(b"synthetic")
    assert audit_key(key, owner_uid=os.getuid() + 1, group_gid=os.getgid()) == (
        "KEY_OWNERSHIP_INVALID",
    )
