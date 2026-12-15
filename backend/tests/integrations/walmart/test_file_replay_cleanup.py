"""Regression coverage for conservative cleanup of shared replay markers."""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from app.integrations.walmart.contract_signing import MAX_TTL_SECONDS, FileReplayStore

KID = "test-key"
REQUEST_ID = "a" * 32


@pytest.mark.parametrize("content", ["", "1", "invalid"])
def test_recent_claim_is_not_reopened(tmp_path: Path, content: str) -> None:
    marker = tmp_path / f"{KID}.{REQUEST_ID}.claim"
    marker.write_text(content, encoding="ascii")
    now = time.time()
    store = FileReplayStore(tmp_path, sweep_every=1)
    assert not store.claim(KID, REQUEST_ID, int(now) + 120, now)
    assert marker.exists()


@pytest.mark.parametrize("content", ["", "invalid"])
def test_old_incomplete_claim_is_retained(tmp_path: Path, content: str) -> None:
    marker = tmp_path / f"{KID}.{REQUEST_ID}.claim"
    marker.write_text(content, encoding="ascii")
    now = time.time()
    old = int(now) - 3 * MAX_TTL_SECONDS
    os.utime(marker, (old, old))
    store = FileReplayStore(tmp_path, sweep_every=1)
    assert not store.claim(KID, REQUEST_ID, int(now) + 120, now)
    assert marker.exists()


def test_old_expired_claim_can_be_cleaned(tmp_path: Path) -> None:
    marker = tmp_path / f"{KID}.{REQUEST_ID}.claim"
    now = time.time()
    old = int(now) - 3 * MAX_TTL_SECONDS
    marker.write_text(str(old), encoding="ascii")
    os.utime(marker, (old, old))
    FileReplayStore(tmp_path)._sweep(now)
    assert not marker.exists()


def test_old_marker_with_future_expiry_is_retained(tmp_path: Path) -> None:
    marker = tmp_path / f"{KID}.{REQUEST_ID}.claim"
    now = time.time()
    marker.write_text(str(int(now) + 120), encoding="ascii")
    old = int(now) - 3 * MAX_TTL_SECONDS
    os.utime(marker, (old, old))
    FileReplayStore(tmp_path)._sweep(now)
    assert marker.exists()


def test_claim_in_progress_cannot_be_reopened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    opened = Event()
    release = Event()
    real_write = os.write

    def paused_write(fd: int, data: bytes) -> int:
        opened.set()
        if not release.wait(timeout=5):
            raise TimeoutError("test did not release writer")
        return real_write(fd, data)

    first = FileReplayStore(tmp_path)
    second = FileReplayStore(tmp_path, sweep_every=1)
    monkeypatch.setattr(os, "write", paused_write)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(first.claim, KID, REQUEST_ID, int(now) + 120, now)
        try:
            assert opened.wait(timeout=5)
            # Do not pause writes in the second claim; if a regression allows it,
            # the assertion must fail immediately rather than deadlock.
            monkeypatch.setattr(os, "write", real_write)
            assert not second.claim(KID, REQUEST_ID, int(now) + 120, now)
        finally:
            release.set()
        assert pending.result(timeout=5)
    assert not second.claim(KID, REQUEST_ID, int(now) + 120, now)
