"""店铺子服务器线路（C2c）：离线测试。假 SSH、假 Token、假 Walmart，没有任何网络。

端到端用例在进程里直接跑真实的 ``wfs_store_exec.execute``（只把 HTTPS 换成假的），所以主服务器
发出去的请求格式和子服务器脚本的校验是同一套。
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from app.core.api import ApiError
from app.integrations.walmart import wfs_store_exec as ex
from app.integrations.walmart.client import WalmartClient
from app.integrations.walmart.contracts import PreparedRequest
from app.integrations.walmart.gateway import InMemoryWriteLedger, WalmartGateway
from app.integrations.walmart.store_server_transport import (
    REMOTE_SCRIPT,
    StoreServerTransport,
    StoreServerUnavailable,
    parse_hosts,
    script_sha256,
)
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.pmc_wfs.walmart_gateway import WalmartCreationGateway
from tests.modules.pmc_wfs.test_creation_walmart import ALLOCATION, CREATED, STORE_ID, snapshot

STORE = "HK2612"
ALIAS = "wmt-hk2612"
TOKEN = "synthetic-short-token"
TICKET = "PMC-HK2612-20261211-01"


def token_provider(calls):
    def provide(store):
        calls.append(store)
        return SimpleNamespace(access_token=TOKEN, store_code=store)

    return provide


class Runner:
    """Fake ssh: answers ``sha256sum`` and the executor run; records argv and stdin."""

    def __init__(self, reply=None, *, sha=None, walmart=None):
        self.reply = reply
        self.sha = sha or script_sha256()
        self.walmart = walmart  # a fake opener: run the real executor in-process
        self.calls = []

    def __call__(self, args, *, data=None, timeout=120):
        self.calls.append((args, data))
        assert args[:2] == ["ssh", "-o"] and ALIAS in args
        remote = args[args.index("--") + 1 :]
        if remote[0] == "sha256sum":
            return 0, f"{self.sha}  {REMOTE_SCRIPT}\n"
        assert remote[:2] == ["python3", REMOTE_SCRIPT] and remote[2:] == ["--store", STORE]
        if self.walmart is not None:
            token, request = data.split("\n", 1)
            reply = ex.execute(token, json.loads(request), STORE, opener=self.walmart)
            return 0, json.dumps(reply) + "\n"
        return 0, json.dumps(self.reply) + "\n"


def prepared(key="inbound_shipments", **params):
    if key == "inbound_shipments":
        defaults = {
            "inboundOrderId": TICKET,
            "fromCreatedDate": 1765000000000,
            "toCreatedDate": 1766000000000,
            "limit": 50,
            "offset": 0,
        }
        return reviewed_registry().prepare(key, params=params or defaults)
    return PreparedRequest(key, "POST", "/v3/x", {}, {}, True)


def transport(runner, calls=None):
    return StoreServerTransport(
        hosts={STORE: ALIAS},
        token_provider=token_provider([] if calls is None else calls),
        runner=runner,
    )


def reply(status=200, data=None, error=None, sent=True, pdf=None):
    return ex._reply(sent, status, error, data, pdf)


# ----- transport ----------------------------------------------------------------------


def test_token_only_travels_on_stdin_after_the_executor_checks_out():
    calls = []
    runner = Runner(reply(200, {"payload": []}))
    result = transport(runner, calls).execute(
        store_code=STORE, request=prepared(), approval_ref=None
    )
    assert result.ok and result.data == {"payload": []}
    assert calls == [STORE]
    (check, _), (run, stdin) = runner.calls
    assert check[-2:] == ["sha256sum", REMOTE_SCRIPT]
    assert all(TOKEN not in part for part in run)  # never on a command line
    assert stdin.startswith(TOKEN + "\n")
    request = json.loads(stdin.split("\n", 1)[1])
    assert (request["store"], request["key"], request["method"]) == (
        STORE,
        "inbound_shipments",
        "GET",
    )


def test_changed_executor_is_refused_before_any_token():
    calls = []
    runner = Runner(reply(200, {}), sha="0" * 64)
    with pytest.raises(StoreServerUnavailable, match="WFS_STORE_EXECUTOR_MISMATCH"):
        transport(runner, calls).execute(store_code=STORE, request=prepared(), approval_ref=None)
    assert calls == [] and len(runner.calls) == 1


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (reply(None, error="WFS_EXEC_TRANSPORT_FAILURE"), "WFS_EXEC_TRANSPORT_FAILURE"),
        (
            reply(None, error="WFS_EXEC_CROSS_STORE_DENIED", sent=False),
            "WFS_EXEC_CROSS_STORE_DENIED",
        ),
        (reply(200, error="WFS_EXEC_RESPONSE_SENSITIVE"), "WFS_EXEC_RESPONSE_SENSITIVE"),
        ({"garbage": True}, "WFS_STORE_SERVER_NO_REPLY"),
    ],
)
def test_no_trustworthy_answer_raises_a_stable_code(answer, code):
    with pytest.raises(StoreServerUnavailable, match=code):
        transport(Runner(answer)).execute(store_code=STORE, request=prepared(), approval_ref=None)


def test_walmart_rejection_and_pdf_are_mapped():
    rejected = transport(Runner(reply(400, {"errors": [{"code": "X"}]}))).execute(
        store_code=STORE, request=prepared(), approval_ref=None
    )
    assert rejected.status_code == 400 and rejected.provider_error == {"errors": [{"code": "X"}]}
    pdf = transport(Runner(reply(200, pdf=b"%PDF-1.4 x"))).execute(
        store_code=STORE, request=prepared(), approval_ref=None
    )
    assert pdf.pdf == b"%PDF-1.4 x" and pdf.content_type == "application/pdf"


def test_unrouted_store_and_unknown_operation_never_reach_ssh():
    runner = Runner(reply(200, {}))
    with pytest.raises(StoreServerUnavailable, match="WFS_STORE_SERVER_NOT_ROUTED"):
        transport(runner).execute(store_code="HK2613", request=prepared(), approval_ref=None)
    other = PreparedRequest("wfs_inbound_shipment_cancel", "DELETE", "/v3/x", {}, None, True)
    with pytest.raises(StoreServerUnavailable, match="WFS_STORE_SERVER_OPERATION_DENIED"):
        transport(runner).execute(store_code=STORE, request=other, approval_ref=None)
    assert runner.calls == []


@pytest.mark.parametrize(
    "raw",
    ['{"HK2612": "wmt hk2612"}', '{"hk2612": "a"}', '{"HK2612": "a", "HK2613": "a"}', "[1]", "x"],
)
def test_host_map_is_strict(raw):
    with pytest.raises(StoreServerUnavailable):
        parse_hosts(raw)
    assert parse_hosts('{"HK2612": "wmt-hk2612"}') == {"HK2612": "wmt-hk2612"}


def test_shipped_executor_is_the_file_next_to_the_transport():
    assert len(script_sha256()) == 64


# ----- end to end: creation gateway → WalmartGateway → transport → real executor ---------


class FakeHttps:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append((request.get_method(), request.full_url))
        status, body = self.answers.pop(0)
        return _Response(status, body)


class _Response:
    def __init__(self, status, body):
        self.status, self._body = status, io.BytesIO(body)

    def read(self, n=-1):
        return self._body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def creation(runner, stores=frozenset({STORE})):
    client = WalmartClient(
        reviewed_registry(),
        allowed_stores=frozenset({STORE}),
        configured_stores=frozenset({STORE}),
        gateway=transport(runner),
    )
    walmart = WalmartGateway(client, audit=lambda record: None, ledger=InMemoryWriteLedger())
    gateway = WalmartCreationGateway(
        walmart, mode="single", store_map={STORE_ID: STORE}, stores=stores
    )
    return gateway, walmart


def test_create_then_label_through_the_store_server():
    walmart_answer = json.dumps(CREATED.data).replace("PMC-HK9901-20261104-01", TICKET).encode()
    https = FakeHttps((200, walmart_answer), (200, b"%PDF-1.4 label"))
    runner = Runner(walmart=https)
    gateway, walmart = creation(runner)
    gateway.validate(snapshot())
    shipments = gateway.create(TICKET, snapshot(), ALLOCATION)
    assert shipments[0]["shipment_id"] == "SHIP123"
    assert walmart.ledger.status(f"create:{TICKET}") == "ok"
    assert gateway.label("SHIP123", snapshot(), cartons=3) == b"%PDF-1.4 label"
    assert https.urls == [
        ("POST", "https://marketplace.walmartapis.com/v3/fulfillment/inbound-shipments"),
        ("POST", "https://marketplace.walmartapis.com/v3/fulfillment/shipment-label"),
    ]
    stdin_payloads = [data for _args, data in runner.calls if data]
    assert all(TOKEN not in json.dumps(json.loads(d.split("\n", 1)[1])) for d in stdin_payloads)


def test_store_without_a_route_is_refused_before_holding_boxes():
    gateway, _ = creation(Runner(reply(200, {})), stores=frozenset({"HK2613"}))
    with pytest.raises(ApiError) as caught:
        gateway.validate(snapshot())
    assert caught.value.code == "WFS_STORE_NOT_ENABLED" and caught.value.status_code == 409


def test_unknown_create_keeps_the_ledger_open_for_read_back():
    from app.modules.pmc_wfs.walmart_gateway import ResultUnknown

    gateway, walmart = creation(Runner(reply(None, error="WFS_EXEC_TRANSPORT_FAILURE")))
    with pytest.raises(ResultUnknown):
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert walmart.ledger.status(f"create:{TICKET}") == "unknown"


# ----- wiring in pmc_wfs.gateway -------------------------------------------------------


def test_store_server_route_counts_as_a_writable_channel(monkeypatch):
    from app.modules.pmc_wfs import gateway as module

    monkeypatch.delenv("SZZSBJ_WALMART_SCF_PROTOCOL", raising=False)
    monkeypatch.delenv(module.ROUTE_ENV, raising=False)
    assert module.channel_can_write() is False
    monkeypatch.setenv(module.ROUTE_ENV, "store-server")
    assert module.channel_can_write() is True


def test_store_server_route_with_bad_hosts_is_disabled_with_a_reason(monkeypatch):
    from app.modules.pmc_wfs import gateway as module

    monkeypatch.setenv("WFS_CREATION_MODE", "single")
    monkeypatch.setenv(module.ROUTE_ENV, "store-server")
    monkeypatch.setenv(module.HOSTS_ENV, "not json")
    module._store_server_gateway.cache_clear()
    disabled = module.get_creation_gateway()
    assert not disabled.enabled and "Walmart 通道配置不可用" in disabled.reason
    assert "WFS_STORE_HOSTS_INVALID" in disabled.reason
    module._store_server_gateway.cache_clear()
