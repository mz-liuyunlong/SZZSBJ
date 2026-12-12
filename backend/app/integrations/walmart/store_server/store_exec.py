"""店铺子服务器执行脚本（公共）。

PMC · WFS 建货件（C2c，2026-12-11）+ 财务 · WFS 费用报表（2026-12-12）。

源文件在 ``app/integrations/walmart/store_server/store_exec.py``，装到子服务器的目标文件名仍是
``wfs_store_exec.py``（C2）；``app.modules.pmc_wfs.wfs_store_exec`` 是本模块的别名。
**改本文件要 PMC 代码AI 一起审**：版本一变，子服务器上的旧脚本指纹对不上，PMC 建货件会停（C6）。
本文件只用 Python 标准库、单文件、不 import app 里任何东西（它在子服务器上单独运行）。

线路：主服务器 → 云函数取短期 Token → SSH 把 Token + 一条请求交给本脚本 → 本脚本请求 Walmart →
结果从标准输出回传。主服务器从不直接请求 Walmart；本机从不持有店铺密钥。

只认这些请求（其余一律拒绝，拒绝发生在联网之前；每个操作逐项校验参数）：
  PMC（建货件，行为、上限、超时与 #424 一致）：
  wfs_inbound_shipment_create  POST /v3/fulfillment/inbound-shipments  建入库单
  inbound_shipments            GET  /v3/fulfillment/inbound-shipments  按单号查
  wfs_shipment_label           POST /v3/fulfillment/shipment-label     取箱唛（PDF）
  财务（WFS 费用报表，只读 + 建报表请求，不改卖家数据）：
  report_requests_list         GET  /v3/reports/reportRequests              列已有报表请求
  report_request_create        POST /v3/reports/reportRequests              建报表请求
  report_request_status_get    GET  /v3/reports/reportRequests/{requestId}  查状态
  report_download              GET  /v3/reports/downloadReport              取下载地址并下载 ZIP
  review_accelerator_items     POST /v3/growth/reviews-accelerator/items    评价加速器清单一页

报表下载：沃尔玛回 downloadURL（预签名地址），本脚本在同一次执行里去取 ZIP：只认 https、
主机必须是 marketplace.walmartapis.com、端口 443、路径在 /v3/ 下；不带 Walmart Token、不跟随重定向、
不读环境代理；ZIP ≤ 3.5MB。下载出错都是 sent=true（报表请求已经发出），不是「没发出」。

输入（标准输入，两行）：第 1 行 = 短期 Token；第 2 行 = 请求 JSON
  {"v": 1, "store": "HK2612", "key": ..., "method": ..., "path": ..., "query": {...},
   "body": {...} | null, "response_kind": "json" | "pdf" | "zip"}
输出（标准输出，一行 JSON）：
  {"v": 1, "sent": bool, "status": int | null, "error": str | null,
   "json": ... | null, "pdf_b64": str | null[, "zip_b64": str]}（zip_b64 只在报表下载成功时出现）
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
    # 财务 · WFS 费用报表（逐项校验见 _validate_report）
    "report_requests_list": ("GET", "/v3/reports/reportRequests", "json"),
    "report_request_create": ("POST", "/v3/reports/reportRequests", "json"),
    "report_request_status_get": ("GET", "/v3/reports/reportRequests/{requestId}", "json"),
    "report_download": ("GET", "/v3/reports/downloadReport", "zip"),
    "review_accelerator_items": ("POST", "/v3/growth/reviews-accelerator/items", "json"),
}
PMC_KEYS = frozenset({"wfs_inbound_shipment_create", "inbound_shipments", "wfs_shipment_label"})
REPORT_KEYS = frozenset(OPERATIONS) - PMC_KEYS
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
# 财务操作：一次执行里下载要两次 HTTP，每次 45 秒（主服务器 SSH 下载 110 秒、其他 50 秒）
REPORT_TIMEOUT = 45
MAX_ZIP = 3 * 1024 * 1024 + 512 * 1024
REPORT_TYPES = frozenset({"SETTLEMENT", "WFS_STORAGE_FEE"})
ITEM_STATUSES = frozenset({"ENROLLED", "COMPLETE", "ELIGIBLE", "ENROLLED_FAV"})
DATE_RANGES = frozenset({"7DAYS", "30DAYS"})
STATUS_PREFIX = "/v3/reports/reportRequests/"
REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{1,128}$")
DATE_QUERY = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2}(\.\d{3})?Z)?$")
DATA_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.000Z$")
SCROLL_ID = re.compile(r"^[!-~]{1,512}$")
SENSITIVE = re.compile(r"(token|secret|authorization|password|client_id)", re.IGNORECASE)


class Rejected(Exception):
    """Refused before anything left this machine."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


def _opener():
    # No proxies from the environment, no redirects.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _reply(sent, status=None, error=None, data=None, pdf=None, zip_bytes=None):
    reply = {
        "v": VERSION,
        "sent": bool(sent),
        "status": status,
        "error": error,
        "json": data,
        "pdf_b64": base64.b64encode(pdf).decode("ascii") if pdf is not None else None,
    }
    if zip_bytes is not None:  # 只有报表下载成功才带，PMC 的回复形状不变
        reply["zip_b64"] = base64.b64encode(zip_bytes).decode("ascii")
    return reply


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
    if request.get("key") in REPORT_KEYS:
        return _validate_report(request)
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


def _scalar_query(query) -> dict:
    if not isinstance(query, dict):
        raise Rejected("WFS_EXEC_QUERY_DENIED")
    if any(not isinstance(v, (str, int)) or isinstance(v, bool) for v in query.values()):
        raise Rejected("WFS_EXEC_QUERY_DENIED")
    return query


def _validate_report(request):
    """财务 5 个操作：方法、路径、返回类型、query、body 逐项核，不合格都在联网前拒绝。"""
    key = request.get("key")
    method, path, kind = OPERATIONS[key]
    if request.get("method") != method or request.get("response_kind", "json") != kind:
        raise Rejected("WFS_EXEC_OPERATION_DENIED")
    req_path = request.get("path")
    if key == "report_request_status_get":
        if (
            not isinstance(req_path, str)
            or not req_path.startswith(STATUS_PREFIX)
            or not REQUEST_ID.fullmatch(req_path[len(STATUS_PREFIX) :])
        ):
            raise Rejected("WFS_EXEC_OPERATION_DENIED")
    elif req_path != path:
        raise Rejected("WFS_EXEC_OPERATION_DENIED")
    query = _scalar_query(request.get("query") or {})
    body = request.get("body")
    if key == "report_requests_list":
        allowed = {"reportType", "requestSubmissionStartDate", "requestSubmissionEndDate"}
        if not set(query) <= allowed or query.get("reportType") not in REPORT_TYPES:
            raise Rejected("WFS_EXEC_QUERY_DENIED")
        for name in ("requestSubmissionStartDate", "requestSubmissionEndDate"):
            if name in query and not DATE_QUERY.fullmatch(str(query[name])):
                raise Rejected("WFS_EXEC_QUERY_DENIED")
        if body is not None:
            raise Rejected("WFS_EXEC_BODY_DENIED")
    elif key == "report_request_create":
        if (
            set(query) != {"reportType", "reportVersion"}
            or query["reportType"] not in REPORT_TYPES
            or query["reportVersion"] != "v1"
        ):
            raise Rejected("WFS_EXEC_QUERY_DENIED")
        if (
            not isinstance(body, dict)
            or set(body) != {"dataStartTime", "dataEndTime"}
            or not all(isinstance(v, str) and DATA_TIME.fullmatch(v) for v in body.values())
        ):
            raise Rejected("WFS_EXEC_BODY_DENIED")
    elif key == "report_request_status_get":
        if query:
            raise Rejected("WFS_EXEC_QUERY_DENIED")
        if body is not None:
            raise Rejected("WFS_EXEC_BODY_DENIED")
    elif key == "report_download":
        if set(query) != {"requestId"} or not REQUEST_ID.fullmatch(str(query["requestId"])):
            raise Rejected("WFS_EXEC_QUERY_DENIED")
        if body is not None:
            raise Rejected("WFS_EXEC_BODY_DENIED")
    else:  # review_accelerator_items
        scroll = query.get("scrollId")
        if (
            set(query) != {"scrollId"}
            or not isinstance(scroll, str)
            or not SCROLL_ID.fullmatch(scroll)
        ):
            raise Rejected("WFS_EXEC_QUERY_DENIED")
        flt = body.get("filter") if isinstance(body, dict) else None
        if (
            not isinstance(body, dict)
            or set(body) != {"filter"}
            or not isinstance(flt, dict)
            or set(flt) != {"itemStatus", "dateRange"}
            or flt["itemStatus"] not in ITEM_STATUSES
            or flt["dateRange"] not in DATE_RANGES
        ):
            raise Rejected("WFS_EXEC_BODY_DENIED")
    return method, req_path, kind, query, body


def _download_url_ok(url) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    lowered = parts.path.lower()
    return (
        parts.scheme == "https"
        and parts.hostname == HOST
        and port in (None, 443)
        and parts.username is None
        and parts.password is None
        and not parts.fragment
        and parts.path.startswith("/v3/")
        and ".." not in parts.path
        and "\\" not in parts.path
        and not any(code in lowered for code in ("%2e", "%2f", "%5c"))
    )


def _download(status, parsed, opener):
    """沃尔玛回了 downloadURL：同一次执行里去取 ZIP。走到这里报表请求已发出，出错都是 sent=true。"""
    url = parsed.get("downloadURL") if isinstance(parsed, dict) else None
    if not isinstance(url, str) or not url:
        return _reply(True, status, "WFS_EXEC_DOWNLOAD_URL_MISSING")
    if not _download_url_ok(url):
        return _reply(True, status, "WFS_EXEC_DOWNLOAD_HOST_DENIED")
    # 预签名地址：不带任何 Walmart 凭证头
    req = urllib.request.Request(url, method="GET", headers={"Accept": "*/*"})
    try:
        response = opener.open(req, timeout=REPORT_TIMEOUT)
    except Exception:
        return _reply(True, status, "WFS_EXEC_DOWNLOAD_FAILED")
    try:
        with response:
            if response.status != 200:
                return _reply(True, status, "WFS_EXEC_DOWNLOAD_FAILED")
            blob = _read(response, MAX_ZIP)
    except ValueError:
        return _reply(True, status, "WFS_EXEC_DOWNLOAD_TOO_LARGE")
    except Exception:
        return _reply(True, status, "WFS_EXEC_DOWNLOAD_FAILED")
    if not blob.startswith(b"PK"):
        return _reply(True, status, "WFS_EXEC_RESPONSE_INVALID")
    return _reply(True, status, None, None, None, zip_bytes=blob)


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
    timeout = REPORT_TIMEOUT if request.get("key") in REPORT_KEYS else TIMEOUT
    try:
        # 建 opener 也放在 try 里：出错同原来一样回 TRANSPORT_FAILURE，不抛出（PMC 审 P3-2）
        opener = opener or _opener()
        response = opener.open(req, timeout=timeout)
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
        if kind == "zip" and 200 <= status < 300:
            return _reply(True, status, "WFS_EXEC_DOWNLOAD_URL_MISSING")
        return _reply(True, status, None, None)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return _reply(True, status, "WFS_EXEC_RESPONSE_INVALID")
    if _sensitive(parsed):
        return _reply(True, status, "WFS_EXEC_RESPONSE_SENSITIVE")
    if kind == "zip" and 200 <= status < 300:
        return _download(status, parsed, opener)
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
