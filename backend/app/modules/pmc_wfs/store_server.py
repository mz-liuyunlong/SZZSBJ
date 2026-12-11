"""PMC · WFS 建货件的写入线路（C2c）。

主服务器 → 云函数取短期 Token → SSH → 店铺子服务器请求 Walmart。只服务 PMC 建货件：
放在 pmc_wfs 模块里，不改公共 Walmart 模块；Token 云函数、PRIVATE_PROXIES 等底层安全
机制原样复用（``token_client.store_token_invoker``），由刘云龙统一管理。

刘云龙 2026-12-11 定的线路：主服务器不直接请求 Walmart，只负责取临时凭证、下发任务、接收结果；
实际外部请求只由该店的子服务器发起（固定出口）。本模块是 ``WalmartClient`` 的受保护网关
（``ProtectedGateway``），所以授权、写入台账、调用审计都沿用 ``WalmartGateway``，不另起一套。

每次执行：
1. 只接受登记过子服务器的店铺、只接受执行脚本认识的 3 个操作；
2. 先核对子服务器上执行脚本的 sha256 与仓库里 ``wfs_store_exec.py`` 一致（SSH 连不上、
   脚本不在都算不通过），不通过就不取 Token；
3. 向该店的 Token 云函数取短期 Token（``token_client.store_token_invoker``）；
4. ``ssh <别名> python3 <脚本> --store <店>``，Token 和请求只走 SSH 标准输入；
5. 解析一行 JSON 结果，换成 ``WalmartResult``。

``readiness`` 只做 1–3（不调 Walmart）：确认创建 / 重试在占箱子之前、worker 在发建货件请求
之前都先过一遍，线路没准备好就直接停下，箱子不占或马上放回（#424 终审）。
真正发请求时拿不到可信答复，抛出带稳定错误码的 ``StoreServerUnavailable``（``RuntimeError``）：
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

# 就绪检查不通过时给运营看的原因（不含主机、IP、Token）
READINESS_REASONS = {
    "WFS_STORE_SERVER_NOT_ROUTED": "这个店铺没有配置子服务器",
    "WFS_STORE_SERVER_SSH_FAILED": "主服务器连不上店铺子服务器",
    "WFS_STORE_EXECUTOR_MISMATCH": "子服务器上的执行脚本不存在或版本不对",
    "WFS_STORE_TOKEN_UNAVAILABLE": "取不到店铺的短期 Token",
}


def readiness_reason(code: str) -> str:
    return READINESS_REASONS.get(code, "子服务器线路检查没通过")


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

    def _alias(self, store_code: str) -> str:
        alias = self._hosts.get(store_code)
        if alias is None:
            raise StoreServerUnavailable("WFS_STORE_SERVER_NOT_ROUTED")
        return alias

    def _check_executor(self, alias: str) -> None:
        """SSH 连得上，且子服务器上的执行脚本与本版本一致（缺失也算不一致）。"""
        rc, out = self._run(_ssh(alias, "sha256sum", REMOTE_SCRIPT), timeout=30)
        if rc == 255 and not out:
            raise StoreServerUnavailable("WFS_STORE_SERVER_SSH_FAILED")
        if rc != 0 or out.split()[:1] != [self._sha]:
            raise StoreServerUnavailable("WFS_STORE_EXECUTOR_MISMATCH")

    def _access_token(self, store_code: str):
        try:
            token = self._token(store_code)
            if not getattr(token, "access_token", None):
                raise ValueError
            return token
        except Exception:
            raise StoreServerUnavailable("WFS_STORE_TOKEN_UNAVAILABLE") from None

    def readiness(self, store_code: str) -> None:
        """不调 Walmart 的就绪检查（#424 终审）：店铺有子服务器、SSH 连得上、执行脚本一致、
        Token 取得到。任何一项不行就抛 ``StoreServerUnavailable``（带稳定错误码），
        调用方据此在占箱子之前、或在发出请求之前停下。Token 取到即丢弃，不保存、不外传。"""
        alias = self._alias(store_code)
        self._check_executor(alias)
        token = self._access_token(store_code)
        del token

    def execute(
        self,
        *,
        store_code: str,
        request: PreparedRequest,
        approval_ref: str | None,
        actor: Mapping[str, str] | None = None,
    ) -> WalmartResult:
        del approval_ref, actor  # authorised and recorded by WalmartGateway
        alias = self._alias(store_code)
        if request.key not in OPERATIONS:
            raise StoreServerUnavailable("WFS_STORE_SERVER_OPERATION_DENIED")
        self._check_executor(alias)
        token = self._access_token(store_code)
        secret = token.access_token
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
