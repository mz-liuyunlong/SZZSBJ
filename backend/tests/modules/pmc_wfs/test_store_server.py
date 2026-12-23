"""店铺子服务器线路（C2c）：离线测试。假 SSH、假 Token、假 Walmart，没有任何网络。

端到端用例在进程里直接跑真实的 ``wfs_store_exec.execute``（只把 HTTPS 换成假的），所以主服务器
发出去的请求格式和子服务器脚本的校验是同一套。
"""

from __future__ import annotations

import io
import json
import shlex
from types import SimpleNamespace

import pytest

from app.core.api import ApiError
from app.integrations.walmart.client import WalmartClient
from app.integrations.walmart.contracts import PreparedRequest
from app.integrations.walmart.gateway import InMemoryWriteLedger, WalmartGateway
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.pmc_wfs import wfs_store_exec as ex
from app.modules.pmc_wfs.store_server import (
    OPERATIONS,
    REMOTE_SCRIPT,
    StoreServerTransport,
    StoreServerUnavailable,
    parse_hosts,
    script_sha256,
)
from app.modules.pmc_wfs.walmart_gateway import WalmartCreationGateway
from tests.modules.pmc_wfs.test_creation_walmart import ALLOCATION, CREATED, STORE_ID, snapshot

STORE = "HK0002"
ALIAS = "wmt-hk0002"
TOKEN = "synthetic-short-token"
TICKET = "PMC-HK0002-20261211-01"


@pytest.fixture(autouse=True)
def synthetic_route(monkeypatch):
    from app.integrations.walmart.planner import STORE_ROUTES

    monkeypatch.setitem(STORE_ROUTES, STORE, (STORE, "192.0.2.1"))


def token_provider(calls):
    def provide(store):
        calls.append(store)
        return SimpleNamespace(access_token=TOKEN, store_code=store)

    return provide


def remote_of(args):
    """The remote command: one shell-escaped argument after ``-- <alias>``."""
    return shlex.split(args[-1])


class Runner:
    """Fake ssh: answers ``sha256sum`` and the executor run; records argv and stdin."""

    def __init__(self, reply=None, *, sha=None, walmart=None, down=None):
        self.reply = reply
        self.down = down  # "ssh": cannot connect; "missing": no executor on the server
        self.sha = sha or script_sha256()
        self.walmart = walmart  # a fake opener: run the real executor in-process
        self.calls = []

    def __call__(self, args, *, data=None, timeout=120):
        self.calls.append((args, data))
        assert args[:2] == ["ssh", "-o"] and args[-3:-1] == ["--", ALIAS]
        remote = remote_of(args)
        if remote[0] == "sha256sum":
            if self.down == "ssh":
                return 255, ""
            if self.down == "missing":
                return 1, ""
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
            "fromCreateDate": "2026-10-01T00:00:00.000Z",
            "toCreateDate": "2026-10-02T23:59:59.999Z",
            "limit": 50,
            "offset": 0,
        }
        return reviewed_registry().prepare(key, params=params or defaults)
    return PreparedRequest(key, "POST", "/v3/x", {}, {}, True)


def transport(runner, calls=None, provider=None):
    return StoreServerTransport(
        hosts={STORE: ALIAS},
        token_provider=provider or token_provider([] if calls is None else calls),
        operations=OPERATIONS,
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
    assert remote_of(check) == ["sha256sum", REMOTE_SCRIPT]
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
        transport(runner).execute(store_code="HK0003", request=prepared(), approval_ref=None)
    other = PreparedRequest("wfs_inbound_shipment_cancel", "DELETE", "/v3/x", {}, None, True)
    with pytest.raises(StoreServerUnavailable, match="WFS_STORE_SERVER_OPERATION_DENIED"):
        transport(runner).execute(store_code=STORE, request=other, approval_ref=None)
    assert runner.calls == []


@pytest.mark.parametrize(
    "raw",
    ['{"HK0002": "wmt hk0002"}', '{"hk0002": "a"}', '{"HK0002": "a", "HK0003": "a"}', "[1]", "x"],
)
def test_host_map_is_strict(raw):
    with pytest.raises(StoreServerUnavailable):
        parse_hosts(raw)
    assert parse_hosts('{"HK0002": "wmt-hk0002"}') == {"HK0002": "wmt-hk0002"}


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


def creation(runner, stores=frozenset({STORE}), provider=None):
    route = transport(runner, provider=provider)
    client = WalmartClient(
        reviewed_registry(),
        allowed_stores=frozenset({STORE}),
        configured_stores=frozenset({STORE}),
        gateway=route,
    )
    walmart = WalmartGateway(client, audit=lambda record: None, ledger=InMemoryWriteLedger())
    gateway = WalmartCreationGateway(
        walmart,
        mode="single",
        store_map={STORE_ID: STORE},
        stores=stores,
        readiness=route.readiness,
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
    gateway, _ = creation(Runner(reply(200, {})), stores=frozenset({"HK0003"}))
    with pytest.raises(ApiError) as caught:
        gateway.validate(snapshot())
    assert caught.value.code == "WFS_STORE_NOT_ENABLED" and caught.value.status_code == 409


def test_unknown_create_keeps_the_ledger_open_for_read_back():
    from app.modules.pmc_wfs.walmart_gateway import ResultUnknown

    gateway, walmart = creation(Runner(reply(None, error="WFS_EXEC_TRANSPORT_FAILURE")))
    with pytest.raises(ResultUnknown):
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert walmart.ledger.status(f"create:{TICKET}") == "unknown"


# ----- 就绪检查（#424 终审 2）：线路没准备好，不占箱子、不发请求 ------------------------


def _ran_executor(runner):
    return [args for args, _ in runner.calls if "python3" in remote_of(args)]


def test_readiness_checks_ssh_executor_and_token_without_calling_walmart():
    calls = []
    runner = Runner(reply(200, {}))
    transport(runner, calls).readiness(STORE)
    assert calls == [STORE]
    assert [remote_of(args) for args, _ in runner.calls] == [["sha256sum", REMOTE_SCRIPT]]
    assert all(data is None for _args, data in runner.calls)  # the token goes nowhere


def _no_token(store):
    raise RuntimeError("SCF said no")


@pytest.mark.parametrize(
    ("down", "provider", "code"),
    [
        ("ssh", None, "WFS_STORE_SERVER_SSH_FAILED"),
        ("missing", None, "WFS_STORE_EXECUTOR_MISMATCH"),
        (None, _no_token, "WFS_STORE_TOKEN_UNAVAILABLE"),
        (None, lambda store: SimpleNamespace(access_token=""), "WFS_STORE_TOKEN_UNAVAILABLE"),
    ],
)
def test_route_not_ready_refuses_before_holding_boxes_and_before_sending(down, provider, code):
    runner = Runner(reply(200, {}), down=down)
    gateway, walmart = creation(runner, provider=provider)
    with pytest.raises(ApiError) as caught:
        gateway.validate(snapshot())  # 确认创建 / 重试: before any box is held
    assert caught.value.code == code and caught.value.status_code == 503
    assert "未占用箱子" in caught.value.message and "HK0002" in caught.value.message
    from app.modules.pmc_wfs.walmart_gateway import NotSent

    with pytest.raises(NotSent) as stopped:
        gateway.create(TICKET, snapshot(), ALLOCATION)  # worker: before the POST
    assert stopped.value.code == code
    assert walmart.ledger.status(f"create:{TICKET}") is None  # nothing opened, nothing sent
    assert _ran_executor(runner) == []


# ----- 正式执行时在交出请求之前失败（#424 复审）：没发出，台账收成 failed、箱子放回 -------


class FlipRunner(Runner):
    """The executor checks out at the readiness check, then no longer at the real run."""

    def __call__(self, args, *, data=None, timeout=120):
        remote = remote_of(args)
        if remote[0] == "sha256sum" and sum(
            1 for a, _ in self.calls if "sha256sum" in remote_of(a)
        ):
            self.calls.append((args, data))
            return 0, f"{'0' * 64}  {REMOTE_SCRIPT}\n"
        return super().__call__(args, data=data, timeout=timeout)


class Tokens:
    """Token provider that fails on the given call numbers (1 = the readiness check)."""

    def __init__(self, fail_at=()):
        self.calls, self.fail_at = 0, set(fail_at)

    def __call__(self, store):
        self.calls += 1
        if self.calls in self.fail_at:
            raise RuntimeError("SCF said no")
        return SimpleNamespace(access_token=TOKEN, store_code=store)


@pytest.mark.parametrize(
    ("runner", "provider", "code"),
    [
        (lambda: Runner(reply(200, {})), lambda: Tokens({2}), "WFS_STORE_TOKEN_UNAVAILABLE"),
        (lambda: FlipRunner(reply(200, {})), None, "WFS_STORE_EXECUTOR_MISMATCH"),
        (
            lambda: Runner(reply(None, error="WFS_EXEC_BODY_DENIED", sent=False)),
            None,
            "WFS_EXEC_BODY_DENIED",
        ),
    ],
)
def test_failure_before_the_request_is_handed_over_is_not_sent(runner, provider, code):
    from app.modules.pmc_wfs.walmart_gateway import NotSent

    fake = runner()
    gateway, walmart = creation(fake, provider=provider() if provider else None)
    with pytest.raises(NotSent) as stopped:
        gateway.create(TICKET, snapshot(), ALLOCATION)  # readiness passed, then this
    assert stopped.value.code == code and "没有发出" in stopped.value.reason
    # The unified gateway recorded "unknown"; the adapter closed it: nothing was sent.
    assert walmart.ledger.status(f"create:{TICKET}") == "failed"
    if code != "WFS_EXEC_BODY_DENIED":
        assert _ran_executor(fake) == []


def test_a_not_sent_failure_can_be_retried_with_the_same_order_id():
    from app.modules.pmc_wfs.walmart_gateway import NotSent

    walmart_answer = json.dumps(CREATED.data).replace("PMC-HK9901-20261104-01", TICKET).encode()
    runner = Runner(walmart=FakeHttps((200, walmart_answer)))
    gateway, walmart = creation(runner, provider=Tokens({2}))  # only the 2nd Token fails
    with pytest.raises(NotSent):
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert _ran_executor(runner) == []
    assert gateway.create(TICKET, snapshot(), ALLOCATION)[0]["shipment_id"] == "SHIP123"
    assert walmart.ledger.status(f"create:{TICKET}") == "ok"


def test_a_refusal_code_claimed_as_sent_stays_unknown():
    from app.modules.pmc_wfs.walmart_gateway import ResultUnknown

    gateway, walmart = creation(Runner(reply(None, error="WFS_EXEC_BODY_DENIED", sent=True)))
    with pytest.raises(ResultUnknown):
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert walmart.ledger.status(f"create:{TICKET}") == "unknown"


def test_no_reply_after_handing_over_stays_unknown():
    from app.modules.pmc_wfs.walmart_gateway import ResultUnknown

    class Silent(Runner):
        def __call__(self, args, *, data=None, timeout=120):
            if "python3" in remote_of(args):
                self.calls.append((args, data))
                return 255, ""  # SSH dropped after the request was handed over
            return super().__call__(args, data=data, timeout=timeout)

    gateway, walmart = creation(Silent())
    with pytest.raises(ResultUnknown):
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert walmart.ledger.status(f"create:{TICKET}") == "unknown"  # read back, never resend


# ----- SSH 写法与已上线的子服务器下发一致（刘云龙 2026-12-12） -------------------------


def test_ssh_argv_is_the_same_form_as_the_existing_dispatch(monkeypatch):
    from app.integrations.walmart import legacy_execution
    from app.modules.pmc_wfs.store_server import _ssh

    captured = []
    monkeypatch.setattr(
        legacy_execution, "_exec", lambda args, **kw: captured.append(args) or (0, "")
    )
    legacy_execution._ssh(ALIAS, ["sha256sum", REMOTE_SCRIPT])
    assert _ssh(ALIAS, "sha256sum", REMOTE_SCRIPT) == captured[0]
    assert _ssh(ALIAS, "sha256sum", REMOTE_SCRIPT)[-3:] == [
        "--",
        ALIAS,
        f"sha256sum {REMOTE_SCRIPT}",
    ]
    # The token never appears in argv; the executor run is one escaped argument.
    run = _ssh(ALIAS, "python3", REMOTE_SCRIPT, "--store", STORE)
    assert shlex.split(run[-1]) == ["python3", REMOTE_SCRIPT, "--store", STORE]


# ----- wiring in pmc_wfs.gateway -------------------------------------------------------


def test_only_the_store_server_route_can_write(monkeypatch):
    """#424 终审 1：线路关了就停止建货件，统一通道协议 3 也不会换成云函数直连。"""
    from app.modules.pmc_wfs import gateway as module

    monkeypatch.setenv("WFS_CREATION_MODE", "single")
    monkeypatch.delenv(module.ROUTE_ENV, raising=False)
    for protocol in (None, "1", "3"):
        if protocol is None:
            monkeypatch.delenv("SZZSBJ_WALMART_SCF_PROTOCOL", raising=False)
        else:
            monkeypatch.setenv("SZZSBJ_WALMART_SCF_PROTOCOL", protocol)
        assert module.channel_can_write() is False
        stopped = module.get_creation_gateway()
        assert not stopped.enabled and stopped.code == "WFS_STORE_SERVER_ROUTE_OFF"
        with pytest.raises(ApiError) as caught:
            stopped.validate({})
        assert caught.value.code == "WFS_STORE_SERVER_ROUTE_OFF"
        assert caught.value.status_code == 503
    assert not hasattr(module, "_production_gateway")  # no cloud-function adapter left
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
