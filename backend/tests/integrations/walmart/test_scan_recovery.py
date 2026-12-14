"""Durable restart metadata tests, no external I/O."""

import json

import pytest

from app.integrations.walmart.pagination import PaginationRejected
from app.integrations.walmart.scan_recovery import FileScanJournal


def test_restart_does_not_reuse_rows_or_cursor(tmp_path):
    tmp_path.chmod(0o700)
    scope = "a" * 64
    with pytest.raises(RuntimeError, match="simulated"):
        with FileScanJournal(tmp_path).scan("job-1", scope) as progress:
            progress(1, 50)
            raise RuntimeError("simulated")
    state = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert state["status"] == "failed" and state["pages"] == 1
    with FileScanJournal(tmp_path).scan("job-1", scope) as progress:
        progress(1, 40)
        progress(2, 60)
    state = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert state == {
        "version": 1,
        "scope": scope,
        "attempt": 2,
        "pages": 2,
        "rows": 60,
        "status": "scan_complete",
    }
    with pytest.raises(PaginationRejected, match="WALMART_SCAN_SCOPE_CHANGED"):
        with FileScanJournal(tmp_path).scan("job-1", "b" * 64):
            pytest.fail("scope mismatch")


def test_same_job_lock_and_private_directory(tmp_path):
    tmp_path.chmod(0o700)
    journal = FileScanJournal(tmp_path)
    with journal.scan("job", "c" * 64):
        with pytest.raises(PaginationRejected, match="WALMART_SCAN_BUSY"):
            with journal.scan("job", "c" * 64):
                pytest.fail("lock bypass")
    tmp_path.chmod(0o755)
    with pytest.raises(PaginationRejected, match="WALMART_SCAN_DIRECTORY_UNSAFE"):
        with journal.scan("job", "c" * 64):
            pytest.fail("unsafe directory")


def test_same_store_session_blocks_different_run_ids(tmp_path):
    tmp_path.chmod(0o700)
    journal = FileScanJournal(tmp_path)
    with journal.scan("first", "a" * 64, session_scope="b" * 64):
        with pytest.raises(PaginationRejected, match="WALMART_SCAN_BUSY"):
            with journal.scan("second", "c" * 64, session_scope="b" * 64):
                pytest.fail("second run entered the same provider session")
        with journal.scan("other", "c" * 64, session_scope="d" * 64):
            pass
    with journal.scan("second", "c" * 64, session_scope="b" * 64):
        pass


def test_shared_journal_missing_state_never_falls_back():
    from app.integrations.walmart.scan_recovery import RedisScanJournal

    class Missing:
        def eval(self, *_):
            return -1

    journal = RedisScanJournal(Missing())
    with pytest.raises(PaginationRejected, match="WALMART_SCAN_JOURNAL_UNAVAILABLE"):
        with journal.scan("job", "a" * 64, session_scope="b" * 64):
            pytest.fail("missing state admitted")
    assert RedisScanJournal.from_env({}) is None
    with pytest.raises(PaginationRejected, match="WALMART_SCAN_JOURNAL_UNAVAILABLE"):
        RedisScanJournal.from_env({"SZZSBJ_WALMART_SCAN_REDIS_URL": "redis://example.invalid"})
