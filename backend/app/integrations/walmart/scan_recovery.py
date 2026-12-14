"""Private durable metadata for a full read scan. Never reuse an old provider cursor."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from app.integrations.walmart.pagination import PaginationRejected


class FileScanJournal:
    """Opt-in, single-host, crash-safe metadata; caller owns publication/idempotency."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @contextmanager
    def scan(
        self, run_id: str, scope: str, *, session_scope: str | None = None
    ) -> Iterator[Callable[[int, int], None]]:
        if (
            not isinstance(run_id, str)
            or not isinstance(scope, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id)
            or not re.fullmatch(r"[0-9a-f]{64}", scope)
        ):
            raise PaginationRejected("WALMART_SCAN_SCOPE_INVALID")
        name = hashlib.sha256(run_id.encode()).hexdigest()
        if session_scope is not None and (
            not isinstance(session_scope, str) or not re.fullmatch(r"[0-9a-f]{64}", session_scope)
        ):
            raise PaginationRejected("WALMART_SCAN_SCOPE_INVALID")
        fd = lock = session_lock = None
        state_name = name + ".json"
        try:
            fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PaginationRejected("WALMART_SCAN_DIRECTORY_UNSAFE")
            if session_scope is not None:
                session_lock = os.open(
                    "session-" + session_scope + ".lock",
                    os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                    0o600,
                    dir_fd=fd,
                )
                self._check_file(session_lock)
                try:
                    fcntl.flock(session_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise PaginationRejected("WALMART_SCAN_BUSY") from None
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
            if session_lock is not None:
                os.close(session_lock)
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


# Shared durable scan metadata. Single pre-provisioned hash; no expiring lease or
# automatic takeover, because an in-flight provider cursor cannot be fenced by Redis.
SCAN_REDIS_ENV = "SZZSBJ_WALMART_SCAN_REDIS_URL"
SCAN_STATE_KEY = "{walmart-read-scan}:state:v1"
_SHARED_SCAN = """
if redis.call('PTTL',KEYS[1]) ~= -1
    or redis.call('HGET',KEYS[1],'version') ~= '1' then return -1 end
local action, run, lock, scope, token = ARGV[1], ARGV[2], ARGV[3], ARGV[4], ARGV[5]
local raw=redis.call('HGET',KEYS[1],run)
local state=nil
if raw then
    state=cjson.decode(raw)
    if state.scope~=scope or state.session~=lock then return 3 end
    if type(state.attempt)~='number' or state.attempt<1 or state.attempt%1~=0
       or type(state.pages)~='number' or state.pages<0 or state.pages%1~=0
       or type(state.rows)~='number' or state.rows<0 or state.rows%1~=0

    or (state.status~='running'
    and state.status~='interrupted'
    and state.status~='scan_complete'
    and state.status~='failed') then return -1 end
end
local held=redis.call('HGET',KEYS[1],lock)
if action=='begin' then
    if held then return 2 end
    if state and (state.status=='running' or state.status=='interrupted') then return -1 end
    local attempt=1
    if state then attempt=state.attempt+1 end
    state={scope=scope,session=lock,token=token,attempt=attempt,pages=0,rows=0,status='running'}
    redis.call('HSET',KEYS[1],run,cjson.encode(state),lock,token)
    return 1
end
if not state or state.token~=token or held~=token then return 4 end
if action=='progress' then
    local pages,rows=tonumber(ARGV[6]),tonumber(ARGV[7])
    if state.status~='running' or not pages or not rows or pages~=state.pages+1
       or rows<state.rows or rows%1~=0 then return 4 end
    state.pages=pages; state.rows=rows
elseif action=='interrupt' then
    if state.status~='running' then return 4 end
    state.status='interrupted'
elseif action=='complete' then
    if state.status~='running' then return 4 end
    state.status='scan_complete'
elseif action=='recover' then
    if (state.status~='running' and state.status~='interrupted') or not ARGV[6] then return 4 end
    state.status='failed'; state.evidence_sha256=ARGV[6]
else return -1 end
redis.call('HSET',KEYS[1],run,cjson.encode(state))
if action=='complete' or action=='recover' then redis.call('HDEL',KEYS[1],lock) end
return 1
"""


class RedisScanJournal:
    """Cross-process/host scan exclusion and restart metadata. No provider rows/cursors.

    An interrupted/unknown scan retains its lock until an authorized supervisor has
    established quiescence and cooldown. A time-based lease is unsafe for single-use
    cursors; Redis cannot cancel/fence an already-dispatched provider request.
    """

    def __init__(self, redis_client: Any) -> None:
        self._redis = redis_client

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> RedisScanJournal | None:
        if SCAN_REDIS_ENV not in env:
            return None
        try:
            url = env[SCAN_REDIS_ENV]
            parts = urlsplit(url)
            if (
                parts.scheme != "rediss"
                or not parts.hostname
                or parts.port == 0
                or parts.query
                or parts.fragment
                or not re.fullmatch(r"(?:/[0-9]+)?", parts.path)
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
            ):
                raise ValueError
            from redis import Redis

            return cls(
                Redis.from_url(
                    url,
                    ssl_cert_reqs="required",
                    ssl_check_hostname=True,
                    socket_connect_timeout=2,
                    socket_timeout=2,
                )
            )
        except Exception:
            raise PaginationRejected("WALMART_SCAN_JOURNAL_UNAVAILABLE") from None

    @staticmethod
    def _fields(run_id: str, scope: str, session_scope: str) -> tuple[str, str]:
        if (
            not isinstance(run_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id)
            or not isinstance(scope, str)
            or not re.fullmatch(r"[0-9a-f]{64}", scope)
            or not isinstance(session_scope, str)
            or not re.fullmatch(r"[0-9a-f]{64}", session_scope)
        ):
            raise PaginationRejected("WALMART_SCAN_SCOPE_INVALID")
        return "run:" + hashlib.sha256(run_id.encode()).hexdigest(), "lock:" + session_scope

    def _change(
        self, action: str, run: str, lock: str, scope: str, token: str, *extra: Any
    ) -> None:
        try:
            result = self._redis.eval(
                _SHARED_SCAN, 1, SCAN_STATE_KEY, action, run, lock, scope, token, *extra
            )
        except Exception:
            raise PaginationRejected("WALMART_SCAN_JOURNAL_UNAVAILABLE") from None
        if type(result) is int and result == 1:
            return
        codes = {
            2: "WALMART_SCAN_BUSY",
            3: "WALMART_SCAN_SCOPE_CHANGED",
            4: "WALMART_SCAN_ATTEMPT_CHANGED",
        }
        raise PaginationRejected(
            codes.get(result, "WALMART_SCAN_JOURNAL_UNAVAILABLE")
            if type(result) is int
            else "WALMART_SCAN_JOURNAL_UNAVAILABLE"
        )

    @contextmanager
    def scan(
        self, run_id: str, scope: str, *, session_scope: str
    ) -> Iterator[Callable[[int, int], None]]:
        run, lock = self._fields(run_id, scope, session_scope)
        token = uuid4().hex
        self._change("begin", run, lock, scope, token)

        def progress(pages: int, rows: int) -> None:
            if type(pages) is not int or type(rows) is not int or pages < 1 or rows < 0:
                raise PaginationRejected("WALMART_SCAN_PROGRESS_INVALID")
            self._change("progress", run, lock, scope, token, pages, rows)

        try:
            yield progress
        except BaseException:
            # Do NOT remove the lock on an uncertain exception or cancellation.
            self._change("interrupt", run, lock, scope, token)
            raise
        else:
            self._change("complete", run, lock, scope, token)

    def interrupted_attempt(
        self, run_id: str, scope: str, *, session_scope: str
    ) -> dict[str, Any] | None:
        run, lock = self._fields(run_id, scope, session_scope)
        try:
            raw = self._redis.hget(SCAN_STATE_KEY, run)
            if raw is None:
                return None
            state = json.loads(raw)
            if state["scope"] != scope or state["session"] != lock:
                raise PaginationRejected("WALMART_SCAN_SCOPE_CHANGED")
            if state["status"] not in ("running", "interrupted"):
                return None
            if not re.fullmatch(r"[0-9a-f]{32}", state["token"]):
                raise ValueError
            return state
        except PaginationRejected:
            raise
        except Exception:
            raise PaginationRejected("WALMART_SCAN_JOURNAL_UNAVAILABLE") from None

    def release_after_quiescence(
        self, run_id: str, scope: str, *, session_scope: str, attempt_token: str, evidence_ref: str
    ) -> None:
        """Supervisor ONLY, after independently verifying worker/provider quiescence.

        A reference is not proof. CAS prevents clearing a newer attempt; no auto-takeover.
        """
        run, lock = self._fields(run_id, scope, session_scope)
        if (
            not isinstance(attempt_token, str)
            or not re.fullmatch(r"[0-9a-f]{32}", attempt_token)
            or not isinstance(evidence_ref, str)
            or not re.fullmatch(r"[A-Za-z0-9:._-]{1,160}", evidence_ref)
        ):
            raise PaginationRejected("WALMART_SCAN_SCOPE_INVALID")
        self._change(
            "recover",
            run,
            lock,
            scope,
            attempt_token,
            hashlib.sha256(evidence_ref.encode()).hexdigest(),
        )
