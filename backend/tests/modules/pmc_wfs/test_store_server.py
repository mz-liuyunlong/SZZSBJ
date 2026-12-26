"""店铺子服务器线路（C2c）：离线测试。假 SSH、假 Token、假 Walmart，没有任何网络。

端到端用例在进程里直接跑真实的 ``wfs_store_exec.execute``（只把 HTTPS 换成假的），所以主服务器
发出去的请求格式和子服务器脚本的校验是同一套。
"""

from __future__ import annotations

import json
import shlex
from types import SimpleNamespace

import pytest

from app.integrations.walmart.contracts import PreparedRequest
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


def test_readiness_checks_ssh_executor_and_token_without_calling_walmart():
    calls = []
    runner = Runner(reply(200, {}))
    transport(runner, calls).readiness(STORE)
    assert calls == [STORE]
    assert [remote_of(args) for args, _ in runner.calls] == [["sha256sum", REMOTE_SCRIPT]]
    assert all(data is None for _args, data in runner.calls)  # the token goes nowhere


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


def test_business_factory_has_no_store_server_fallback(monkeypatch):
    from app.db import session
    from app.modules.pmc_wfs import gateway
    from app.modules.walmart_scf import persistence

    monkeypatch.setattr(session, "get_session_factory", lambda: object())

    def unavailable(factory):
        raise RuntimeError

    monkeypatch.setattr(persistence, "build_production_gateway", unavailable)
    monkeypatch.setenv("SZZSBJ_WALMART_WFS_ROUTE", "store-server")
    monkeypatch.setenv("WFS_CREATION_MODE", "batch")
    assert gateway.get_creation_gateway().code == "WFS_GATEWAY_UNAVAILABLE"
    assert not hasattr(gateway, "_store_server_gateway")
