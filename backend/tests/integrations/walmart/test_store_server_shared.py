"""店铺子服务器线路公共层（2026-12-12，方案乙）：PMC 的条件 C1～C5 + 财务 5 个操作。

离线：假 SSH、假 Token、假 Walmart，没有网络。PMC 自己的测试（tests/modules/pmc_wfs/ 下
test_store_server.py、test_wfs_store_exec.py）原样照跑；
这里钉住搬家前后不能变的东西和财务新增的校验。
"""

from __future__ import annotations

import ast
import base64
import hashlib
import io
import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.integrations.walmart.store_server import store_exec as ex
from app.integrations.walmart.store_server import transport as tr
from app.integrations.walmart.unified_api import reviewed_registry

STORE = "HK0002"
SETTLEMENT = {"reportType": "SETTLEMENT"}
V1 = {"reportType": "SETTLEMENT", "reportVersion": "v1"}
Q, B, OP = "WFS_EXEC_QUERY_DENIED", "WFS_EXEC_BODY_DENIED", "WFS_EXEC_OPERATION_DENIED"
ALIAS = "wmt-hk0002"
TOKEN = "synthetic-short-token"
EXEC_FILE = Path(tr.__file__).with_name("store_exec.py")


# ---------------------------------------------------------------- C1：PMC 的别名


def test_pmc_modules_are_aliases_of_the_shared_ones():
    from app.modules.pmc_wfs import store_server as pmc_transport
    from app.modules.pmc_wfs import wfs_store_exec as pmc_exec

    assert pmc_transport is tr and pmc_exec is ex
    # 下划线名字、运行时 import 照旧
    assert pmc_exec._reply is ex._reply
    from app.modules.pmc_wfs.store_server import NOT_SENT_CODES, readiness_reason

    assert NOT_SENT_CODES is tr.NOT_SENT_CODES and readiness_reason is tr.readiness_reason


# ---------------------------------------------------------------- C2：指纹、标准库、目标文件名


def test_fingerprint_reads_the_shared_executor_and_install_name_is_unchanged():
    assert tr.script_sha256() == hashlib.sha256(EXEC_FILE.read_bytes()).hexdigest()
    # Pin the exact installation target without publishing the deployment path in fixtures.
    assert hashlib.sha256(tr.REMOTE_SCRIPT.encode()).hexdigest() == (
        "3f9abdfe5c1f03b86ab398a72991079d8cd522994a42660c66cc12b11f413cf1"
    )


def test_executor_imports_only_the_standard_library():
    tree = ast.parse(EXEC_FILE.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    assert names <= {"__future__", "argparse", "base64", "json", "re", "sys", "urllib", "uuid"}


# ---------------------------------------------------------------- C3：operations 必填


def _provider(calls):
    def provide(store):
        calls.append(store)
        return SimpleNamespace(access_token=TOKEN, store_code=store)

    return provide


def test_operations_is_required_and_limits_the_caller():
    with pytest.raises(TypeError):
        tr.StoreServerTransport(  # type: ignore[call-arg]
            hosts={STORE: ALIAS}, token_provider=_provider([])
        )
    with pytest.raises(tr.StoreServerUnavailable, match="WFS_STORE_SERVER_OPERATION_DENIED"):
        tr.StoreServerTransport(
            hosts={STORE: ALIAS}, token_provider=_provider([]), operations={"orders_list"}
        )
    calls, runs = [], []

    def runner(args, *, data=None, timeout=120):
        runs.append(args)
        return 0, ""

    pmc = tr.StoreServerTransport(
        hosts={STORE: ALIAS},
        token_provider=_provider(calls),
        operations=tr.OPERATIONS,
        runner=runner,
    )
    request = reviewed_registry().prepare("report_requests_list", params=SETTLEMENT)
    with pytest.raises(tr.StoreServerUnavailable, match="WFS_STORE_SERVER_OPERATION_DENIED"):
        pmc.execute(store_code=STORE, request=request, approval_ref=None)
    assert calls == [] and runs == []  # 拒绝发生在 SSH、取 Token 之前


@pytest.mark.parametrize(
    "op_timeouts",
    [
        {"orders_list": 50},
        {"report_download": 0},
        {"report_download": 301},
        {"report_download": "9"},
    ],
)
def test_op_timeouts_only_for_own_operations_within_1_to_300_seconds(op_timeouts):
    with pytest.raises(ValueError, match="WFS_STORE_TIMEOUT_INVALID"):
        tr.StoreServerTransport(
            hosts={STORE: ALIAS},
            token_provider=_provider([]),
            operations=tr.REPORT_OPERATIONS,
            op_timeouts=op_timeouts,
        )
    with pytest.raises(ValueError, match="WFS_STORE_TIMEOUT_INVALID"):
        tr.StoreServerTransport(  # PMC 的操作不许被别的调用方的超时覆盖
            hosts={STORE: ALIAS},
            token_provider=_provider([]),
            operations=tr.OPERATIONS,
            op_timeouts={"report_download": 110},
        )


def test_executor_never_raises_when_building_the_opener_fails(monkeypatch):
    def broken():
        raise OSError("no opener")

    monkeypatch.setattr(ex, "_opener", broken)
    request_ = req("report_requests_list", query=SETTLEMENT)
    reply = ex.execute(TOKEN, request_, STORE)
    assert reply["sent"] is True and reply["error"] == "WFS_EXEC_TRANSPORT_FAILURE"


# ---------------------------------------------------------------- C4：NOT_SENT_CODES 钉死


BEFORE_NOT_SENT = frozenset(
    {
        "WFS_STORE_SERVER_NOT_ROUTED",
        "WFS_STORE_SERVER_SSH_FAILED",
        "WFS_STORE_EXECUTOR_MISMATCH",
        "WFS_STORE_TOKEN_UNAVAILABLE",
        "WFS_STORE_SERVER_OPERATION_DENIED",
        "WFS_EXEC_TOKEN_INVALID",
        "WFS_EXEC_REQUEST_INVALID",
        "WFS_EXEC_CROSS_STORE_DENIED",
        "WFS_EXEC_OPERATION_DENIED",
        "WFS_EXEC_QUERY_DENIED",
        "WFS_EXEC_BODY_DENIED",
        "WFS_EXEC_STORE_INVALID",
        "WFS_EXEC_INPUT_TOO_LARGE",
    }
)
SENT_CODES = (
    "WFS_EXEC_DOWNLOAD_URL_MISSING",
    "WFS_EXEC_DOWNLOAD_HOST_DENIED",
    "WFS_EXEC_DOWNLOAD_FAILED",
    "WFS_EXEC_DOWNLOAD_TOO_LARGE",
    "WFS_EXEC_RESPONSE_INVALID",
    "WFS_EXEC_TRANSPORT_FAILURE",
)


def test_not_sent_codes_are_exactly_what_they_were_and_download_errors_are_not_in_them():
    # The strict-mode rejection occurs before token acquisition or SSH dispatch.
    assert tr.NOT_SENT_CODES == BEFORE_NOT_SENT | {"WFS_STORE_SERVER_V3_REQUIRED"}
    assert not set(SENT_CODES) & tr.NOT_SENT_CODES
    executor_source = EXEC_FILE.read_text(encoding="utf-8")
    for code in SENT_CODES[:4]:
        assert code in executor_source  # 这些码确实由脚本在 sent=true 时给出


def test_sent_true_with_a_refusal_code_is_still_unknown():
    with pytest.raises(tr.StoreServerUnavailable, match="WFS_STORE_SERVER_RESULT_UNKNOWN"):
        tr._result({"v": 1, "sent": True, "status": None, "error": "WFS_EXEC_QUERY_DENIED"})


@pytest.mark.parametrize("code", SENT_CODES[:4])
def test_download_errors_surface_as_their_own_code_not_as_not_sent(code):
    with pytest.raises(tr.StoreServerUnavailable) as caught:
        tr._result({"v": 1, "sent": True, "status": 200, "error": code, "json": None})
    assert caught.value.code == code and code not in tr.NOT_SENT_CODES


# ---------------------------------------------------------------- C5：PMC 的上限 / 超时不变


def test_pmc_limits_and_timeouts_are_unchanged():
    assert (ex.MAX_JSON, ex.MAX_PDF, ex.MAX_ERROR, ex.TIMEOUT) == (1 << 20, 4 << 20, 64 << 10, 60)
    assert (tr.SSH_TIMEOUT, tr.CHECK_TIMEOUT) == (120, 30)
    assert ex.QUERY_KEYS == frozenset(
        {
            "inboundOrderId",
            "shipmentId",
            "fromCreateDate",
            "toCreateDate",
            "limit",
            "offset",
            "status",
        }
    )
    assert {k: ex.OPERATIONS[k] for k in ex.PMC_KEYS} == {
        "wfs_inbound_shipment_create": ("POST", "/v3/fulfillment/inbound-shipments", "json"),
        "inbound_shipments": ("GET", "/v3/fulfillment/inbound-shipments", "json"),
        "wfs_shipment_label": ("POST", "/v3/fulfillment/shipment-label", "pdf"),
    }
    assert tr.OPERATIONS == ex.PMC_KEYS and tr.REPORT_OPERATIONS == ex.REPORT_KEYS


def test_pmc_reply_shape_has_no_zip_field():
    assert set(ex._reply(True, 200, None, {"a": 1})) == {
        "v",
        "sent",
        "status",
        "error",
        "json",
        "pdf_b64",
    }


# ---------------------------------------------------------------- 财务 5 个操作（执行脚本）


class Response:
    def __init__(self, status, body):
        self.status = status
        self._body = io.BytesIO(body)

    def read(self, n=-1):
        return self._body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def req(key, *, path=None, query=None, body=None):
    method, default_path, kind = ex.OPERATIONS[key]
    return {
        "v": 1,
        "store": STORE,
        "key": key,
        "method": method,
        "path": path or default_path,
        "query": query or {},
        "body": body,
        "response_kind": kind,
    }


RANGE = {"dataStartTime": "2026-10-01T00:00:00.000Z", "dataEndTime": "2026-10-31T23:59:59.000Z"}
FILTER = {"filter": {"itemStatus": "ENROLLED", "dateRange": "7DAYS"}}
STATUS_PATH = "/v3/reports/reportRequests/r-1"
OK = [
    req("report_requests_list", query=SETTLEMENT),
    req(
        "report_requests_list",
        query={"reportType": "WFS_STORAGE_FEE", "requestSubmissionStartDate": "2026-11-12"},
    ),
    req("report_request_create", query=V1, body=RANGE),
    req("report_request_status_get", path=STATUS_PATH),
    req("review_accelerator_items", query={"scrollId": "*"}, body=FILTER),
]


@pytest.mark.parametrize("request_", OK)
def test_report_operations_pass_validation_with_a_45s_timeout_and_the_token_header(request_):
    opener = Opener(Response(200, b'{"ok": true}'))
    reply = ex.execute(TOKEN, request_, STORE, opener=opener)
    assert reply["sent"] is True and reply["status"] == 200 and reply["json"] == {"ok": True}
    ((sent, timeout),) = opener.requests
    assert timeout == 45 and sent.get_header("Wm_sec.access_token") == TOKEN
    assert sent.full_url.startswith("https://marketplace.walmartapis.com/v3/")


DOWNLOAD = req("report_download", query={"requestId": "r-1"})
LIST_BAD_DATE = {**SETTLEMENT, "requestSubmissionStartDate": "x"}
BAD_STATUS = {"filter": {"itemStatus": "OPTED_OUT", "dateRange": "7DAYS"}}
UP_DOTS = "/v3/reports/reportRequests/../orders"


@pytest.mark.parametrize(
    ("request_", "code"),
    [
        (req("report_requests_list", query={}), Q),
        (req("report_requests_list", query={"reportType": "ITEM"}), Q),
        (req("report_requests_list", query={**SETTLEMENT, "limit": 5}), Q),
        (req("report_requests_list", query=LIST_BAD_DATE), Q),
        (req("report_requests_list", query=SETTLEMENT, body={}), B),
        (req("report_request_create", query=SETTLEMENT, body=RANGE), Q),
        (req("report_request_create", query={**V1, "reportVersion": "v2"}, body=RANGE), Q),
        (req("report_request_create", query=V1, body={}), B),
        (req("report_request_create", query=V1, body={**RANGE, "extra": "1"}), B),
        (req("report_request_create", query=V1, body={**RANGE, "dataEndTime": "2026-10-31"}), B),
        (req("report_request_status_get", path=UP_DOTS), OP),
        (req("report_request_status_get", path=STATUS_PATH, query={"a": "1"}), Q),
        (req("report_download", query={}), Q),
        (req("report_download", query={"requestId": "a/b"}), Q),
        (req("review_accelerator_items", query={"scrollId": "*"}, body={}), B),
        (req("review_accelerator_items", query={"scrollId": "*"}, body=BAD_STATUS), B),
        (req("review_accelerator_items", query={"scrollId": "a b"}, body=FILTER), Q),
        ({**DOWNLOAD, "response_kind": "json"}, OP),
        ({**req("report_requests_list", query=SETTLEMENT), "method": "POST"}, OP),
    ],
)
def test_report_operations_refuse_anything_else_before_the_network(request_, code):
    opener = Opener()
    reply = ex.execute(TOKEN, request_, STORE, opener=opener)
    assert reply["sent"] is False and reply["error"] == code
    assert opener.requests == []


GOOD_URL = "https://marketplace.walmartapis.com/v3/reports/downloads/r-1.zip?sig=abc"


def link(url=GOOD_URL):
    return Response(200, json.dumps({"downloadURL": url}).encode())


def test_download_follows_the_presigned_link_without_the_token():
    blob = b"PK\x03\x04synthetic"
    opener = Opener(link(), Response(200, blob))
    reply = ex.execute(TOKEN, DOWNLOAD, STORE, opener=opener)
    assert reply["sent"] is True and reply["error"] is None
    assert base64.b64decode(reply["zip_b64"]) == blob
    (first, _), (second, timeout) = opener.requests
    assert first.get_header("Wm_sec.access_token") == TOKEN
    assert second.full_url == GOOD_URL and timeout == 45
    assert not [h for h, _ in second.header_items() if h.lower().startswith("wm_")]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/v3/x.zip",
        "http://marketplace.walmartapis.com/v3/x.zip",
        "https://marketplace.walmartapis.com:8443/v3/x.zip",
        "https://user:pw@marketplace.walmartapis.com/v3/x.zip",
        "https://marketplace.walmartapis.com/other/x.zip",
        "https://marketplace.walmartapis.com/v3/../x.zip",
        "https://marketplace.walmartapis.com/v3/%2e%2e/x.zip",
    ],
)
def test_download_refuses_other_hosts_and_paths_as_sent(url):
    opener = Opener(link(url))
    reply = ex.execute(TOKEN, DOWNLOAD, STORE, opener=opener)
    assert reply["sent"] is True and reply["error"] == "WFS_EXEC_DOWNLOAD_HOST_DENIED"
    assert len(opener.requests) == 1  # 只发了 downloadReport，没去取那个地址


def test_download_errors_are_sent_true():
    too_big = Response(200, b"PK" + b"0" * (ex.MAX_ZIP + 1))
    cases = [
        (Opener(Response(200, b"{}")), "WFS_EXEC_DOWNLOAD_URL_MISSING"),
        (Opener(link(), too_big), "WFS_EXEC_DOWNLOAD_TOO_LARGE"),
        (Opener(link(), OSError("reset")), "WFS_EXEC_DOWNLOAD_FAILED"),
        (Opener(link(), Response(200, b"not a zip")), "WFS_EXEC_RESPONSE_INVALID"),
    ]
    for opener, code in cases:
        reply = ex.execute(TOKEN, DOWNLOAD, STORE, opener=opener)
        assert reply["sent"] is True and reply["error"] == code and "zip_b64" not in reply


# ---------------------------------------------------------------- 主服务器传输层（财务）


class Runner:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, args, *, data=None, timeout=120):
        self.calls.append((args, timeout))
        # 与 legacy_execution._ssh 同一写法（#433）：-- <别名> <一个转义好的远端命令>
        assert args[-3:-1] == ["--", ALIAS]
        remote = shlex.split(args[-1])
        if remote[0] == "sha256sum":
            return 0, f"{tr.script_sha256()}  {tr.REMOTE_SCRIPT}\n"
        return 0, json.dumps(self.reply) + "\n"


def test_report_transport_returns_zip_bytes_and_uses_per_operation_timeouts():
    blob = b"PK\x03\x04synthetic"
    runner = Runner(ex._reply(True, 200, None, None, None, zip_bytes=blob))
    transport = tr.StoreServerTransport(
        hosts={STORE: ALIAS},
        token_provider=_provider([]),
        operations=tr.REPORT_OPERATIONS,
        runner=runner,
        op_timeouts={"report_download": 110},
    )
    request = reviewed_registry().prepare("report_download", params={"requestId": "r-1"})
    result = transport.execute(store_code=STORE, request=request, approval_ref=None)
    assert result.ok and result.zip_bytes == blob and result.content_type == "application/zip"
    (_, check_timeout), (_, run_timeout) = runner.calls
    assert (check_timeout, run_timeout) == (30, 110)


def test_strict_mode_refuses_unsigned_store_worker_before_ssh_or_token(monkeypatch):
    calls = []

    def no_ssh(*args, **kwargs):
        pytest.fail("legacy SSH")

    # Even a transport cached before the mode changed must refuse execution.
    transport = tr.StoreServerTransport(
        hosts={STORE: ALIAS},
        token_provider=_provider(calls),
        operations=tr.REPORT_OPERATIONS,
        runner=no_ssh,
    )
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    request = reviewed_registry().prepare("report_requests_list", params=SETTLEMENT)
    with pytest.raises(tr.StoreServerUnavailable, match="WFS_STORE_SERVER_V3_REQUIRED"):
        transport.readiness(STORE)
    with pytest.raises(tr.StoreServerUnavailable, match="WFS_STORE_SERVER_V3_REQUIRED"):
        transport.execute(store_code=STORE, request=request, approval_ref=None)
    assert calls == []
