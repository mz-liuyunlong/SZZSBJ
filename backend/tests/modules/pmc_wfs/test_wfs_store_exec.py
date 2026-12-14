"""店铺子服务器执行脚本（C2c）：离线测试，没有网络、没有真实 Token、没有 Walmart。"""

from __future__ import annotations

import base64
import io
import json
import urllib.error

import pytest

from app.modules.pmc_wfs import wfs_store_exec as ex

STORE = "HK2612"
TOKEN = "synthetic-short-token"


def req(key="wfs_inbound_shipment_create", **extra):
    method, path, kind = ex.OPERATIONS.get(key, ("DELETE", "/v3/other", "json"))
    value = {
        "v": 1,
        "store": STORE,
        "key": key,
        "method": method,
        "path": path,
        "query": {},
        "body": {"inboundOrderId": "PMC-HK2612-20261211-01"} if method == "POST" else None,
        "response_kind": kind,
    }
    value.update(extra)
    return value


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
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize(
    ("request_", "token", "code"),
    [
        (req(store="HK2613"), TOKEN, "WFS_EXEC_CROSS_STORE_DENIED"),
        (req(key="wfs_inbound_shipment_cancel"), TOKEN, "WFS_EXEC_OPERATION_DENIED"),
        (req(path="/v3/fulfillment/inbound-preview"), TOKEN, "WFS_EXEC_OPERATION_DENIED"),
        (req(method="DELETE"), TOKEN, "WFS_EXEC_OPERATION_DENIED"),
        (req("inbound_shipments", body={"x": 1}), TOKEN, "WFS_EXEC_BODY_DENIED"),
        (req("inbound_shipments", query={"url": "x"}), TOKEN, "WFS_EXEC_QUERY_DENIED"),
        (req(body=None), TOKEN, "WFS_EXEC_BODY_DENIED"),
        (req(v=2), TOKEN, "WFS_EXEC_REQUEST_INVALID"),
        (req(), "", "WFS_EXEC_TOKEN_INVALID"),
        (req(), "two words", "WFS_EXEC_TOKEN_INVALID"),
    ],
)
def test_anything_unexpected_is_refused_before_the_network(request_, token, code):
    opener = Opener(Response(200, b"{}"))
    reply = ex.execute(token, request_, STORE, opener=opener)
    assert reply["sent"] is False and reply["error"] == code
    assert opener.requests == []


def test_create_goes_to_walmart_with_the_token_only_in_the_header():
    opener = Opener(Response(200, json.dumps({"status": "OK", "payload": []}).encode()))
    reply = ex.execute(TOKEN, req(), STORE, opener=opener)
    assert reply == {
        "v": 1,
        "sent": True,
        "status": 200,
        "error": None,
        "json": {"status": "OK", "payload": []},
        "pdf_b64": None,
    }
    (sent,) = opener.requests
    assert sent.full_url == "https://marketplace.walmartapis.com/v3/fulfillment/inbound-shipments"
    assert sent.get_method() == "POST"
    assert sent.get_header("Wm_sec.access_token") == TOKEN
    assert TOKEN not in json.dumps(reply)


def test_read_back_query_and_empty_answer():
    opener = Opener(Response(204, b""))
    query = {"inboundOrderId": "PMC-HK2612-20261211-01", "limit": 50}
    reply = ex.execute(TOKEN, req("inbound_shipments", query=query), STORE, opener=opener)
    assert (reply["sent"], reply["status"], reply["json"]) == (True, 204, None)
    assert "inboundOrderId=PMC-HK2612-20261211-01" in opener.requests[0].full_url


def test_label_comes_back_as_pdf():
    opener = Opener(Response(200, b"%PDF-1.4 synthetic"))
    reply = ex.execute(TOKEN, req("wfs_shipment_label"), STORE, opener=opener)
    assert base64.b64decode(reply["pdf_b64"]) == b"%PDF-1.4 synthetic"
    assert opener.requests[0].get_header("Accept") == "application/pdf"


def test_walmart_rejection_is_returned_with_its_body():
    body = json.dumps({"errors": [{"code": "INVALID_REQUEST", "description": "bad"}]}).encode()
    error = urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(body))
    reply = ex.execute(TOKEN, req(), STORE, opener=Opener(error))
    assert (reply["sent"], reply["status"], reply["error"]) == (True, 400, None)
    assert reply["json"]["errors"][0]["code"] == "INVALID_REQUEST"


def test_network_failure_is_unknown_not_refused():
    reply = ex.execute(TOKEN, req(), STORE, opener=Opener(OSError("reset")))
    assert (reply["sent"], reply["status"], reply["error"]) == (
        True,
        None,
        "WFS_EXEC_TRANSPORT_FAILURE",
    )


def test_sensitive_answer_is_withheld():
    body = json.dumps({"access_token": "x"}).encode()
    reply = ex.execute(TOKEN, req(), STORE, opener=Opener(Response(200, body)))
    assert reply["error"] == "WFS_EXEC_RESPONSE_SENSITIVE" and reply["json"] is None


def test_main_reads_token_and_request_from_stdin(monkeypatch):
    seen = {}

    def fake(token, request, bound_store, opener=None):
        seen.update(token=token, key=request["key"], store=bound_store)
        return ex._reply(True, 200, None, {"ok": True})

    monkeypatch.setattr(ex, "execute", fake)
    out = io.StringIO()
    stdin = io.StringIO(TOKEN + "\n" + json.dumps(req()) + "\n")
    assert ex.main(["--store", STORE], stdin=stdin, stdout=out) == 0
    assert seen == {"token": TOKEN, "key": "wfs_inbound_shipment_create", "store": STORE}
    assert TOKEN not in out.getvalue()
    assert json.loads(out.getvalue())["json"] == {"ok": True}


def test_self_test_needs_no_input():
    out = io.StringIO()
    assert ex.main(["--store", STORE, "--self-test"], stdout=out) == 0
    assert json.loads(out.getvalue())["self_test"] == "PASS"
