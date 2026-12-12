"""WFS 建货件 · 店铺子服务器执行脚本（C2c，Rocky / 刘云龙 2026-12-11）。

线路：主服务器 → 云函数取短期 Token → SSH 把 Token + 一条请求交给本脚本 → 本脚本请求 Walmart →
结果从标准输出回传。主服务器从不直接请求 Walmart；本机从不持有店铺密钥。

只认 3 种请求（其余一律拒绝，拒绝发生在联网之前）：
  wfs_inbound_shipment_create  POST /v3/fulfillment/inbound-shipments  建入库单
  inbound_shipments            GET  /v3/fulfillment/inbound-shipments  按单号查
  wfs_shipment_label           POST /v3/fulfillment/shipment-label     取箱唛（PDF）

输入（标准输入，两行）：第 1 行 = 短期 Token；第 2 行 = 请求 JSON
  {"v": 1, "store": "HK2612", "key": ..., "method": ..., "path": ..., "query": {...},
   "body": {...} | null, "response_kind": "json" | "pdf"}
输出（标准输出，一行 JSON）：
  {"v": 1, "sent": bool, "status": int | null, "error": str | null,
   "json": ... | null, "pdf_b64": str | null}
  sent=false：请求没有发出（校验不过）；sent=true 且 status=null：发出后结果不明。

Token 只在内存里，不写文件、不进命令行、不打印。只用 Python 标准库（子服务器无额外依赖）。
安装位置：/opt/szzsbj/walmart/wfs_exec/wfs_store_exec.py（root 所有、其他用户只读）；
主服务器每次执行前核对本文件的 sha256，与仓库版本不一致就不执行。
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

VERSION = 1
HOST = "marketplace.walmartapis.com"
STORE = re.compile(r"^(?:HK|CN)[0-9]{4}$")
OPERATIONS = {
    "wfs_inbound_shipment_create": ("POST", "/v3/fulfillment/inbound-shipments", "json"),
    "inbound_shipments": ("GET", "/v3/fulfillment/inbound-shipments", "json"),
    "wfs_shipment_label": ("POST", "/v3/fulfillment/shipment-label", "pdf"),
}
QUERY_KEYS = frozenset(
    {
        "inboundOrderId",
        "shipmentId",
        "fromCreatedDate",
        "toCreatedDate",
        "limit",
        "offset",
        "status",
    }
)
MAX_INPUT = 512 * 1024
MAX_JSON = 1024 * 1024
MAX_PDF = 4 * 1024 * 1024
MAX_ERROR = 64 * 1024
TIMEOUT = 60
SENSITIVE = re.compile(r"(token|secret|authorization|password|client_id)", re.IGNORECASE)


class Rejected(Exception):
    """Refused before anything left this machine."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


def _opener():
    # No proxies from the environment, no redirects.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _reply(sent, status=None, error=None, data=None, pdf=None):
    return {
        "v": VERSION,
        "sent": bool(sent),
        "status": status,
        "error": error,
        "json": data,
        "pdf_b64": base64.b64encode(pdf).decode("ascii") if pdf is not None else None,
    }


def _sensitive(value) -> bool:
    if isinstance(value, dict):
        return any(SENSITIVE.search(str(k)) or _sensitive(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_sensitive(v) for v in value)
    return False


def _validate(token: str, request, bound_store: str):
    if not token or len(token) > 8192 or any(c.isspace() for c in token):
        raise Rejected("WFS_EXEC_TOKEN_INVALID")
    if not isinstance(request, dict) or request.get("v") != VERSION:
        raise Rejected("WFS_EXEC_REQUEST_INVALID")
    if request.get("store") != bound_store:
        raise Rejected("WFS_EXEC_CROSS_STORE_DENIED")
    spec = OPERATIONS.get(request.get("key"))
    if spec is None:
        raise Rejected("WFS_EXEC_OPERATION_DENIED")
    method, path, kind = spec
    if request.get("method") != method or request.get("path") != path:
        raise Rejected("WFS_EXEC_OPERATION_DENIED")
    if request.get("response_kind", "json") != kind:
        raise Rejected("WFS_EXEC_OPERATION_DENIED")
    query = request.get("query") or {}
    if not isinstance(query, dict) or not set(query) <= QUERY_KEYS:
        raise Rejected("WFS_EXEC_QUERY_DENIED")
    if any(not isinstance(v, (str, int)) or isinstance(v, bool) for v in query.values()):
        raise Rejected("WFS_EXEC_QUERY_DENIED")
    body = request.get("body")
    if method == "GET" and body is not None:
        raise Rejected("WFS_EXEC_BODY_DENIED")
    if method == "POST" and not isinstance(body, dict):
        raise Rejected("WFS_EXEC_BODY_DENIED")
    return method, path, kind, query, body


def _read(response, limit: int) -> bytes:
    data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("WFS_EXEC_RESPONSE_TOO_LARGE")
    return data


def execute(token: str, request, bound_store: str, opener=None):
    """One request; returns the reply dict. Never raises."""
    try:
        method, path, kind, query, body = _validate(token, request, bound_store)
    except Rejected as error:
        return _reply(False, error=str(error))
    url = "https://" + HOST + path
    if query:
        url += "?" + urllib.parse.urlencode({k: str(v) for k, v in sorted(query.items())})
    headers = {
        "WM_SEC.ACCESS_TOKEN": token,
        "WM_SVC.NAME": "Walmart Marketplace",
        "WM_QOS.CORRELATION_ID": str(uuid.uuid4()),
        "WM_MARKET": "US",
        "Accept": "application/pdf" if kind == "pdf" else "application/json",
    }
    data = None
    if body is not None:
        data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        response = (opener or _opener()).open(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as error:
        status = error.code
        try:
            raw = _read(error, MAX_ERROR)
        except Exception:
            return _reply(True, status, "WFS_EXEC_RESPONSE_INVALID")
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = {"text": raw.decode("utf-8", errors="replace")[:2000]}
        if _sensitive(parsed):
            return _reply(True, status, "WFS_EXEC_RESPONSE_SENSITIVE")
        return _reply(True, status, None, parsed)
    except Exception:
        # The request may have left: the caller treats the outcome as unknown.
        return _reply(True, None, "WFS_EXEC_TRANSPORT_FAILURE")
    try:
        with response:
            status = response.status
            if kind == "pdf" and 200 <= status < 300:
                pdf = _read(response, MAX_PDF)
                if not pdf.startswith(b"%PDF"):
                    return _reply(True, status, "WFS_EXEC_RESPONSE_INVALID")
                return _reply(True, status, None, None, pdf)
            raw = _read(response, MAX_JSON)
    except Exception:
        return _reply(True, None, "WFS_EXEC_RESPONSE_INVALID")
    if status == 204 or not raw:
        return _reply(True, status, None, None)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return _reply(True, status, "WFS_EXEC_RESPONSE_INVALID")
    if _sensitive(parsed):
        return _reply(True, status, "WFS_EXEC_RESPONSE_SENSITIVE")
    return _reply(True, status, None, parsed)


def main(argv=None, stdin=None, stdout=None) -> int:
    parser = argparse.ArgumentParser(description="WFS store-server executor (token on stdin)")
    parser.add_argument("--store", required=True)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    out = stdout or sys.stdout
    if not STORE.fullmatch(args.store):
        out.write(json.dumps(_reply(False, error="WFS_EXEC_STORE_INVALID")) + "\n")
        return 2
    if args.self_test:
        out.write(json.dumps({"v": VERSION, "self_test": "PASS", "store": args.store}) + "\n")
        return 0
    raw = (stdin or sys.stdin).read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        reply = _reply(False, error="WFS_EXEC_INPUT_TOO_LARGE")
    else:
        lines = raw.split("\n", 1)
        token = lines[0].strip()
        try:
            request = json.loads(lines[1]) if len(lines) > 1 else None
        except ValueError:
            request = None
        reply = execute(token, request, args.store)
        del token
    out.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
