"""PMC · WFS 建货件的写入线路（C2c）。

主服务器 → 云函数取短期 Token → SSH → 店铺子服务器请求 Walmart。只服务 PMC 建货件：
放在 pmc_wfs 模块里，不改公共 Walmart 模块；Token 云函数、PRIVATE_PROXIES 等底层安全
机制原样复用（``token_client.store_token_invoker``），由刘云龙统一管理。

刘云龙 2026-12-11 定的线路：主服务器不直接请求 Walmart，只负责取临时凭证、下发任务、接收结果；
实际外部请求只由该店的子服务器发起（固定出口）。本模块是 ``WalmartClient`` 的受保护网关
（``ProtectedGateway``），所以授权、写入台账、调用审计都沿用 ``WalmartGateway``，不另起一套。

每次执行：
1. 只接受登记过子服务器的店铺、只接受执行脚本认识的 3 个操作；
2. 先核对子服务器上执行脚本的 sha256 与仓库里 ``wfs_store_exec.py`` 一致，不一致就不取 Token；
3. 向该店的 Token 云函数取短期 Token（``token_client.store_token_invoker``）；
4. ``ssh <别名> python3 <脚本> --store <店>``，Token 和请求只走 SSH 标准输入；
5. 解析一行 JSON 结果，换成 ``WalmartResult``。

任何拿不到可信答复的情况都抛出带稳定错误码的 ``StoreServerUnavailable``（``RuntimeError``）：
``WalmartGateway`` 会把写入台账记成 unknown，之后只能按单号回查，不会盲目重发。
Token 不进命令行、日志、异常或返回值。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.contracts import PreparedRequest

SCRIPT_NAME = "wfs_store_exec.py"
REMOTE_SCRIPT = "/opt/szzsbj/walmart/wfs_exec/" + SCRIPT_NAME
OPERATIONS = frozenset({"wfs_inbound_shipment_create", "inbound_shipments", "wfs_shipment_label"})
_STORE = re.compile(r"^(?:HK|CN)[0-9]{4}$")
_ALIAS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CODE = re.compile(r"^[A-Z0-9_]{4,64}$")
MAX_REPLY = 8 * 1024 * 1024

Runner = Callable[..., tuple[int, str]]


def script_sha256() -> str:
    """sha256 of the executor shipped with this release (what the store server must run)."""
    return hashlib.sha256((Path(__file__).with_name(SCRIPT_NAME)).read_bytes()).hexdigest()


class StoreServerUnavailable(RuntimeError):
    """Stable, non-sensitive code; the outcome of a write is unknown."""

    @property
    def code(self) -> str:
        return str(self)


def parse_hosts(raw: str) -> dict[str, str]:
    """``{"HK2612": "wmt-hk2612"}``: store code -> the main server's existing SSH alias."""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        raise StoreServerUnavailable("WFS_STORE_HOSTS_INVALID") from None
    if not isinstance(data, dict):
        raise StoreServerUnavailable("WFS_STORE_HOSTS_INVALID")
    hosts: dict[str, str] = {}
    for store, alias in data.items():
        if not (isinstance(store, str) and _STORE.fullmatch(store)):
            raise StoreServerUnavailable("WFS_STORE_HOSTS_INVALID")
        if not (isinstance(alias, str) and _ALIAS.fullmatch(alias)):
            raise StoreServerUnavailable("WFS_STORE_HOSTS_INVALID")
        hosts[store] = alias
    if len(set(hosts.values())) != len(hosts):
        raise StoreServerUnavailable("WFS_STORE_HOST_SHARED")
    return hosts


def run_ssh(args: list[str], *, data: str | None = None, timeout: int = 120) -> tuple[int, str]:
    """Run ssh with a minimal environment; stderr is discarded (it may echo hosts)."""
    try:
        result = subprocess.run(
            args,
            input=data,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            env={"HOME": os.environ.get("HOME", "/root"), "PATH": "/usr/bin:/bin"},
        )
        return result.returncode, result.stdout[:MAX_REPLY]
    except (OSError, subprocess.TimeoutExpired):
        return 255, ""


def _ssh(alias: str, *remote: str) -> list[str]:
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=15",
        alias,
        "--",
        *remote,
    ]


class StoreServerTransport:
    """``ProtectedGateway`` for the store-server route (one alias per store, no fallback)."""

    def __init__(
        self,
        *,
        hosts: Mapping[str, str],
        token_provider: Callable[[str], Any],
        runner: Runner = run_ssh,
        expected_sha256: str | None = None,
        timeout: int = 120,
    ) -> None:
        if not hosts:
            raise StoreServerUnavailable("WFS_STORE_HOSTS_INVALID")
        self._hosts = dict(hosts)
        self._token = token_provider
        self._run = runner
        self._sha = expected_sha256 or script_sha256()
        self._timeout = timeout

    @property
    def stores(self) -> frozenset[str]:
        return frozenset(self._hosts)

    def execute(
        self,
        *,
        store_code: str,
        request: PreparedRequest,
        approval_ref: str | None,
        actor: Mapping[str, str] | None = None,
    ) -> WalmartResult:
        del approval_ref, actor  # authorised and recorded by WalmartGateway
        alias = self._hosts.get(store_code)
        if alias is None:
            raise StoreServerUnavailable("WFS_STORE_SERVER_NOT_ROUTED")
        if request.key not in OPERATIONS:
            raise StoreServerUnavailable("WFS_STORE_SERVER_OPERATION_DENIED")
        rc, out = self._run(_ssh(alias, "sha256sum", REMOTE_SCRIPT), timeout=30)
        if rc != 0 or out.split()[:1] != [self._sha]:
            raise StoreServerUnavailable("WFS_STORE_EXECUTOR_MISMATCH")
        try:
            token = self._token(store_code)
            secret = token.access_token
        except Exception:
            raise StoreServerUnavailable("WFS_STORE_TOKEN_UNAVAILABLE") from None
        payload = json.dumps(
            {
                "v": 1,
                "store": store_code,
                "key": request.key,
                "method": request.method,
                "path": request.path,
                "query": dict(request.query or {}),
                "body": request.body,
                "response_kind": request.response_kind,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
        rc, out = self._run(
            _ssh(alias, "python3", REMOTE_SCRIPT, "--store", store_code),
            data=secret + "\n" + payload + "\n",
            timeout=self._timeout,
        )
        del secret, token
        reply = _last_json(out)
        if rc != 0 or reply is None or reply.get("v") != 1:
            raise StoreServerUnavailable("WFS_STORE_SERVER_NO_REPLY")
        return _result(reply)


def _last_json(out: str) -> dict[str, Any] | None:
    for line in reversed(out.strip().splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        return value if isinstance(value, dict) else None
    return None


def _result(reply: Mapping[str, Any]) -> WalmartResult:
    status = reply.get("status")
    error = reply.get("error")
    if not isinstance(status, int) or isinstance(status, bool):
        code = error if isinstance(error, str) and _CODE.fullmatch(error) else None
        if reply.get("sent") is False and code:
            # Refused on the store server before anything left: still reported as a failure
            # code, never as a Walmart answer.
            raise StoreServerUnavailable(code)
        raise StoreServerUnavailable(code or "WFS_STORE_SERVER_RESULT_UNKNOWN")
    if error:
        # Walmart answered but the body could not be trusted (too large / invalid / sensitive).
        raise StoreServerUnavailable(
            error
            if isinstance(error, str) and _CODE.fullmatch(error)
            else "WFS_STORE_RESPONSE_INVALID"
        )
    data = reply.get("json")
    if 200 <= status < 300:
        pdf_b64 = reply.get("pdf_b64")
        if pdf_b64:
            try:
                pdf = base64.b64decode(pdf_b64, validate=True)
            except ValueError:
                raise StoreServerUnavailable("WFS_STORE_RESPONSE_INVALID") from None
            return WalmartResult(status, None, content_type="application/pdf", pdf=pdf)
        return WalmartResult(status, data)
    return WalmartResult(status, None, provider_error=data)
