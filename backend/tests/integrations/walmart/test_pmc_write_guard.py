"""Exercise the host path through HTTP/1.1 with an in-memory network stream."""

import httpcore
import pytest

from app.integrations.walmart.client import WalmartClient, WriteLeaseLost
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.gateway import (
    Actor,
    GatewayError,
    InMemoryWriteLedger,
    WalmartGateway,
)
from app.integrations.walmart.planner import STORE_ROUTES
from app.integrations.walmart.routed_scf import RoutedScfGateway
from app.integrations.walmart.scf_read_factory import RefreshingScfApi
from app.integrations.walmart.tencent_api import TemporaryTencentIdentity, _send_extensions
from app.integrations.walmart.unified_api import reviewed_registry

STORE = "HK9901"
LABEL = "wfs_shipment_label"
KEY = "label:SHIP001:abcdef123456"


@pytest.mark.parametrize(
    "stage",
    [
        "missing",
        "expired",
        "unverifiable",
        "ledger",
        "approval",
        "identity",
        "connect",
        "tls",
        "headers",
        "last_check_freeze",
        "timeout",
    ],
)
def test_host_write_deadline(monkeypatch, stage):
    monkeypatch.setitem(STORE_ROUTES, STORE, (STORE, "192.0.2.1"))
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    active = stage != "expired"
    frames = []
    timeouts = []

    def guard():
        if stage == "unverifiable":
            raise RuntimeError
        return 0.75 if active else 0.0

    def pause(point):
        nonlocal active
        if stage == point:
            active = False

    class Stream:
        def start_tls(self, **kwargs):
            pause("tls")
            return self

        def get_extra_info(self, info):
            return None

        def write(self, data, timeout):
            if data:
                frame = "headers" if data.startswith(b"POST ") else "body"
                if frame == "body":
                    # Scheduler freezes after the last application check, inside write().
                    pause("last_check_freeze")
                frames.append(frame)
                timeouts.append(timeout)
                pause(frame)

        def read(self, max_bytes, timeout):
            timeouts.append(timeout)
            raise httpcore.ReadTimeout

        def close(self):
            pass

    def connect(self, **kwargs):
        timeouts.append(kwargs["timeout"])
        pause("connect")
        return Stream()

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)

    class Identity:
        def get_identity(self):
            pause("identity")
            return TemporaryTencentIdentity("fixture-id", "fixture-key", "fixture-session")

    class Ledger(InMemoryWriteLedger):
        def begin(self, *args, **kw):
            super().begin(*args, **kw)
            pause("ledger")

    def approve(event):
        assert "write_guard" not in event
        pause("approval")
        return sha256_hex(event)

    registry = reviewed_registry()
    route = RoutedScfGateway(
        RefreshingScfApi(Identity()),
        function_by_store={STORE: "szzsbj-walmart-hk9901-executor"},
        function_qualifier="protected-shared",
        bridge_version=3,
        signer=ContractSigner.generate(kid="gw-test", registry=registry),
        owner_approval=approve,
    )
    ledger = Ledger()
    client = WalmartClient(registry, allowed_stores=frozenset({STORE}), gateway=route)
    api = WalmartGateway(client, audit=[].append, ledger=ledger, protected_non_get=True)
    options = {} if stage == "missing" else {"write_guard": guard}

    def send():
        api.call(
            STORE,
            LABEL,
            actor=Actor.system("pmc-wfs-creation", operations={LABEL}, store_codes={STORE}),
            approval_ref="confirm:00000000-0000-4000-8000-000000000001",
            idempotency_key=KEY,
            body={
                "shipmentId": "SHIP001",
                "labelSize": "X4_6",
                "labelFormat": "PDF",
                "loadTypes": [{"loadType": "SINGLE SKU", "count": "2"}],
            },
            **options,
        )

    with pytest.raises(GatewayError if stage == "timeout" else WriteLeaseLost):
        send()
    print(
        f"{stage} headers={frames.count('headers')} bodies={frames.count('body')} "
        f"ledger={ledger.status(KEY)}"
    )
    if stage in ("missing", "expired", "unverifiable"):
        assert ledger.status(KEY) is None
    else:
        assert ledger.status(KEY) == ("unknown" if stage == "timeout" else "attempting")
        active = True
        with pytest.raises(GatewayError):
            send()
        assert ledger.entries[KEY]["attempts"] == 1
    assert all(0 < t <= 0.75 for t in timeouts)
    if stage in ("last_check_freeze", "timeout"):
        assert frames == ["headers", "body"]
    elif stage == "headers":
        assert frames == ["headers"]
    else:
        assert frames == []


def test_reselected_connection_checks_each_attempt():
    seconds = iter([2.0, 1.0, 0.0])
    options = _send_extensions(lambda: next(seconds), 12.0)
    trace = options["trace"]
    trace("http11.send_request_headers.started", {})
    assert options["timeout"]["write"] == 1.0
    with pytest.raises(WriteLeaseLost):
        trace("http11.send_request_headers.started", {})


@pytest.mark.parametrize(
    "order,key",
    [
        ("001", None),
        ("001", ""),
        ("001", " "),
        ("001", 1),
        ("001", b"create:001"),
        ("001", "create:1"),
        ("001", "create:001X"),
        ("001", "CREATE:001"),
        ("001", "create:001 "),
        (None, "create:None"),
        (True, "create:True"),
        (123, "create:123"),
        ("", "create:"),
        (" ", "create: "),
        (" 001", "create:001"),
    ],
)
def test_pmc_requires_exact_create_key_before_ledger(monkeypatch, order, key):
    from tests.modules.pmc_wfs import test_creation_walmart as w

    monkeypatch.setitem(STORE_ROUTES, STORE, (STORE, "192.0.2.1"))
    transport = w.ScriptedTransport(w.CREATED)
    ledger = InMemoryWriteLedger()
    audit = []
    api = WalmartGateway(
        WalmartClient(reviewed_registry(), allowed_stores=frozenset({STORE}), gateway=transport),
        audit=audit.append,
        ledger=ledger,
        protected_non_get=True,
        delegated_stores=frozenset({STORE}),
    )
    operation = "wfs_inbound_shipment_create"
    body = w.inbound_order("001", w.snapshot(), w.ALLOCATION)
    if order is None:
        del body["inboundOrderId"]
    else:
        body["inboundOrderId"] = order
    with pytest.raises(GatewayError) as error:
        api.call(
            STORE,
            operation,
            actor=Actor.system("pmc-wfs-creation", operations={operation}),
            body=body,
            approval_ref=w.snapshot()["approval_ref"],
            idempotency_key=key,
            write_guard=lambda: 60.0,
        )
    if order == "001":
        assert error.value.code == "WALMART_WRITE_IDEMPOTENCY_MISMATCH"
    assert not ledger.entries and not transport.requests
    assert audit and all(record.outcome != "attempt" for record in audit)


@pytest.mark.parametrize("pmc", [True, False])
def test_create_key_scope_and_snapshot(monkeypatch, pmc):
    from tests.modules.pmc_wfs import test_creation_walmart as w

    monkeypatch.setitem(STORE_ROUTES, STORE, (STORE, "192.0.2.1"))
    transport = w.ScriptedTransport(w.CREATED)
    ledger = InMemoryWriteLedger()
    body = w.inbound_order("001", w.snapshot(), w.ALLOCATION)

    def audit(record):
        if pmc and record.outcome == "attempt":
            body["inboundOrderId"] = "002"

    api = WalmartGateway(
        WalmartClient(reviewed_registry(), allowed_stores=frozenset({STORE}), gateway=transport),
        audit=audit,
        ledger=ledger,
        protected_non_get=True,
        delegated_stores=frozenset({STORE}),
    )
    operation = "wfs_inbound_shipment_create"
    api.call(
        STORE,
        operation,
        actor=Actor.system("pmc-wfs-creation" if pmc else "other-task", operations={operation}),
        body=body,
        approval_ref=w.snapshot()["approval_ref"],
        idempotency_key="create:001" if pmc else None,
        write_guard=lambda: 60.0,
    )
    (entry,) = ledger.entries
    if pmc:
        assert entry == "create:001" and body["inboundOrderId"] == "002"
    else:
        assert entry.startswith("gw:")
    assert transport.requests[0].request.body["inboundOrderId"] == "001"
