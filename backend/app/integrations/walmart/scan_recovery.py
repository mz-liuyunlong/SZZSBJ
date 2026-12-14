"""Private durable metadata for a full read scan. Never reuse an old provider cursor."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.integrations.walmart.pagination import PaginationRejected


class FileScanJournal:
    """Opt-in, single-host, crash-safe metadata; caller owns publication/idempotency."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @contextmanager
    def scan(self, run_id: str, scope: str) -> Iterator[Callable[[int, int], None]]:
        if (
            not isinstance(run_id, str)
            or not isinstance(scope, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id)
            or not re.fullmatch(r"[0-9a-f]{64}", scope)
        ):
            raise PaginationRejected("WALMART_SCAN_SCOPE_INVALID")
        name = hashlib.sha256(run_id.encode()).hexdigest()
        fd = lock = None
        state_name = name + ".json"
        try:
            fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PaginationRejected("WALMART_SCAN_DIRECTORY_UNSAFE")
            lock = os.open(
                name + ".lock",
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
                dir_fd=fd,
            )
            self._check_file(lock)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PaginationRejected("WALMART_SCAN_BUSY") from None
            previous = self._read(fd, state_name)
            if previous is not None and previous["scope"] != scope:
                raise PaginationRejected("WALMART_SCAN_SCOPE_CHANGED")
            attempt = 1 if previous is None else previous["attempt"] + 1
            pages = rows = 0

            def save(status: str) -> None:
                self._save(
                    fd,
                    state_name,
                    {
                        "version": 1,
                        "scope": scope,
                        "attempt": attempt,
                        "pages": pages,
                        "rows": rows,
                        "status": status,
                    },
                )

            def progress(page_count: int, row_count: int) -> None:
                nonlocal pages, rows
                if page_count != pages + 1 or row_count < rows:
                    raise PaginationRejected("WALMART_SCAN_PROGRESS_INVALID")
                pages, rows = page_count, row_count
                save("running")

            save("running")
            try:
                yield progress
            except BaseException:
                save("failed")
                raise
            else:
                save("scan_complete")
        except PaginationRejected:
            raise
        except (OSError, ValueError, TypeError, KeyError):
            raise PaginationRejected("WALMART_SCAN_JOURNAL_UNAVAILABLE") from None
        finally:
            if lock is not None:
                os.close(lock)
            if fd is not None:
                os.close(fd)

    @staticmethod
    def _check_file(fd: int) -> None:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise PaginationRejected("WALMART_SCAN_DIRECTORY_UNSAFE")

    @classmethod
    def _read(cls, directory: int, name: str) -> dict[str, Any] | None:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
        try:
            cls._check_file(fd)
            raw = os.read(fd, 4097)
            if len(raw) > 4096:
                raise ValueError
            state = json.loads(raw)
            if (
                not isinstance(state, dict)
                or set(state) != {"version", "scope", "attempt", "pages", "rows", "status"}
                or state["version"] != 1
                or not isinstance(state["scope"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", state["scope"])
                or any(
                    type(state[k]) is not int or state[k] < 0 for k in ("attempt", "pages", "rows")
                )
                or state["attempt"] < 1
                or state["status"] not in ("running", "failed", "scan_complete")
            ):
                raise ValueError
            return state
        finally:
            os.close(fd)

    @staticmethod
    def _save(directory: int, name: str, state: dict[str, Any]) -> None:
        temp = name + "." + uuid4().hex
        fd = os.open(
            temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(json.dumps(state, sort_keys=True).encode())
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass
