"""WFS 确认创建 → 发 Walmart → 回查 → 箱唛（C2b，Rocky 2026-11-04 / 2026-12-08）。

Database tests need the disposable domestic_chain_ci cluster (DOMESTIC_CHAIN_DB_TESTS=1; the CI
"Domestic chain" job). The worker opens its own sessions, so these tests commit for real into a
database that exists only for this module. Walmart is a scripted fake: no network, no
credential, no real call. Accounts, stores and order ids are synthetic.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.api import ApiError
from app.modules.integration_sync.execution_registry import EXECUTION_FAMILIES
from app.modules.pmc_domestic import packing_service
from app.modules.pmc_wfs import creation_task
from app.modules.pmc_wfs.board import CreationRows, RowQuery
from app.modules.pmc_wfs.creation_config import POLL_MAX_ATTEMPTS
from app.modules.pmc_wfs.creation_models import (
    WfsBoxHold,
    WfsCreation,
    WfsCreationEvent,
    WfsCreationTicket,
)
from app.modules.pmc_wfs.creation_schemas import AllocationCommand, CreationCommand
from app.modules.pmc_wfs.creation_service import CreationService, confirmation
from app.modules.pmc_wfs.creation_worker import run_operation
from app.modules.pmc_wfs.gateway import DisabledGateway
from app.modules.pmc_wfs.pending import PendingReader
from app.modules.pmc_wfs.walmart_gateway import DefinitiveRejection, ResultUnknown
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic
from tests.modules.pmc_domestic.test_packing_fee import seed

STORE_CODE = "HK9901"
ADDRESS = {
    "address_line1": "100 Test Way",
    "city": "Testville",
    "state_code": "CA",
    "postal_code": "90000",
    "country_code": "US",
}
PDF = b"%PDF-1.4 synthetic label"


class FakeWalmart:
    """Scripted stand-in for ``WalmartCreationGateway``; records every call."""

    enabled = True
    reason = None
    mode = "batch"

    def __init__(self, *, create=None, reconcile=None):
        self.create_answers = list(create or [])
        self.reconcile_answers = list(reconcile or [])
        self.calls: list[tuple] = []

    def validate(self, snapshot):
        self.calls.append(("validate",))

    def store_code(self, snapshot):
        return STORE_CODE

    def create(self, order_id, snapshot, allocation):
        self.calls.append(("create", order_id, snapshot.get("approval_ref")))
        answer = self.create_answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def reconcile(self, order_id, snapshot):
        self.calls.append(("reconcile", order_id))
        answer = self.reconcile_answers.pop(0) if self.reconcile_answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer

    def label(self, shipment_id, snapshot, cartons=None):
        self.calls.append(("label", shipment_id, cartons))
        return PDF

    def kinds(self):
        return [c[0] for c in self.calls]


def shipped(sid="SHIP001", fc="ATL1"):
    return [{"shipment_id": sid, "fc": fc, "cartons": None}]


# ----- unit -----------------------------------------------------------------------------


def test_task_is_a_registered_task_center_family():
    assert EXECUTION_FAMILIES[("walmart", creation_task.INTERFACE_KEY)] == "wfs_creation"


def test_confirmation_record_is_required():
    assert confirmation(SimpleNamespace(snapshot={})) is None
    record = {"approval_ref": "confirm:k", "by": "7", "at": "2026-12-08T00:00:00+00:00"}
    assert confirmation(SimpleNamespace(snapshot={"confirmation": record})) == record


def test_due_actions_follow_the_ticket_states():
    now = datetime.now(UTC)
    t = lambda state, **result: SimpleNamespace(state=state, result=result)  # noqa: E731
    assert creation_task.due_actions([t("QUEUED")], now) == ["execute"]
    later = (now + timedelta(minutes=2)).isoformat()
    assert creation_task.due_actions([t("RUNNING", polling={"next_at": later})], now) == []
    due = (now - timedelta(seconds=1)).isoformat()
    assert creation_task.due_actions([t("RUNNING", polling={"next_at": due})], now) == ["poll"]
    assert creation_task.due_actions([t("SUCCEEDED", requested="labels")], now) == ["labels"]


# ----- database -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine():
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "wfs_create")
    eng = None
    try:
        upgraded = _alembic(url, database, "head")
        assert upgraded.returncode == 0, upgraded.stderr
        eng = sa.create_engine(url.set(database=database), hide_parameters=True)
        yield eng
    finally:
        if eng is not None:
            eng.dispose()
        drop_database(url, database)


@pytest.fixture
def factory(engine, monkeypatch):
    # The write guard only knows the local dev / test databases; this one is a disposable
    # database on the CI cluster, created and dropped by this module.
    monkeypatch.setattr(packing_service, "database_write_allowed", lambda env, url: True)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _service(session, account, gateway, dispatched):
    reader = PendingReader(session, frozenset({account}), None)
    return CreationService(reader, gateway, lambda ident, action: dispatched.append(action))


def _command(order, box, preview_hash, account, boxes=(2,), key=None):
    return CreationCommand(
        order_id=order.id,
        expected_version=order.version,
        expected_box_version=box.version,
        shipping_boxes=sum(boxes),
        shipment_count=len(boxes),
        shipment_boxes=list(boxes),
        source_account_ref=account,
        preview_hash=preview_hash,
        idempotency_key=key or uuid4(),
        return_address=ADDRESS,
    )


def _confirm(factory, gateway, boxes=(2,)):
    """Seed one packing order (2 boxes, 4 + 6 pcs), preview and confirm; returns ids."""
    dispatched: list[str] = []
    with factory() as s:
        account, order, box, _lines = seed(s)
        svc = _service(s, account, gateway, dispatched)
        allocation = AllocationCommand(
            order_id=order.id,
            expected_version=order.version,
            expected_box_version=box.version,
            shipping_boxes=sum(boxes),
            shipment_count=len(boxes),
            shipment_boxes=list(boxes),
        )
        preview = svc.preview(allocation)
        op = svc.confirm(_command(order, box, preview.preview_hash, account, boxes), "7")
        # confirm() commits and expires the session; keep plain values for after it closes.
        order = _plain(order)
    return account, order, box, op, dispatched


def _plain(order):
    return SimpleNamespace(
        id=order.id,
        version=order.version,
        item_id=order.item_id,
        source_account_ref=order.source_account_ref,
    )


def _tickets(factory, ident):
    with factory() as s:
        return list(
            s.scalars(
                select(WfsCreationTicket)
                .where(WfsCreationTicket.operation_id == ident)
                .order_by(WfsCreationTicket.number)
            )
        )


def _holds(factory, order_id):
    with factory() as s:
        return s.scalar(
            select(func.count()).select_from(WfsBoxHold).where(WfsBoxHold.order_id == order_id)
        )


def test_confirm_holds_boxes_records_who_and_dispatches(factory):
    gateway = FakeWalmart()
    account, order, _box, op, dispatched = _confirm(factory, gateway)
    assert op.state == "QUEUED" and op.created_by == "7"
    assert dispatched == ["execute"]
    assert _holds(factory, order.id) == 2
    with factory() as s:
        stored = s.get(WfsCreation, op.id)
        record = confirmation(stored)
        assert record["by"] == "7" and record["approval_ref"].startswith("confirm:")
        snap = stored.snapshot["order"]
        # #407 review P3: the list and its search read these keys from the snapshot.
        for key in ("pk", "sku", "item_id", "gtin", "msku", "store_name", "product_name"):
            assert key in snap
        assert snap["is_test"] is True and snap["box_set"]["completed_at"]
        listed = CreationRows(PendingReader(s, frozenset({account}), None)).list(RowQuery())
    assert [r.status for r in listed.items] == ["submitting"]  # every box is on the ticket


def test_success_assigns_our_order_id_reads_fc_and_fetches_labels(factory):
    gateway = FakeWalmart(create=[shipped(fc=None)], reconcile=[None, shipped(fc="ATL1")])
    account, order, _box, op, _ = _confirm(factory, gateway)
    gateway.calls.clear()  # confirm() already checked the switch once
    run_operation(factory, gateway, op.id, "execute")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "SUCCEEDED"
    assert ticket.inbound_order_id.startswith(f"PMC-{STORE_CODE}-")
    assert ticket.inbound_order_id.endswith("-01")
    assert ticket.result["shipments"]["SHIP001"]["fc"] == "ATL1"
    assert ticket.result["labels"]["SHIP001"]["state"] == "READY"
    # 8088 order: look the id up first, create, then read back right away for the FC.
    assert gateway.kinds()[:4] == ["validate", "reconcile", "create", "reconcile"]
    assert ("create", ticket.inbound_order_id, f"confirm:{_key(factory, op.id)}") in gateway.calls
    assert _holds(factory, order.id) == 2  # created boxes stay held
    with factory() as s:
        assert s.get(WfsCreation, op.id).state == "SUCCEEDED"
        svc = _service(s, account, gateway, [])
        assert svc.label(op.id, "SHIP001") == PDF
        assert svc.label(op.id, "SHIP001", actor="7") == PDF
        assert svc.read(op.id).tickets[0].shipments[0].prints == 1
        rows = CreationRows(PendingReader(s, frozenset({account}), None)).list(
            RowQuery(keyword=order.item_id)
        )
    assert [(r.status, r.shipment_id, r.fc) for r in rows.items] == [("created", "SHIP001", "ATL1")]


def _key(factory, ident):
    with factory() as s:
        return s.get(WfsCreation, ident).idempotency_key


def test_rejection_frees_boxes_and_retry_reads_back_before_resending(factory):
    gateway = FakeWalmart(
        create=[DefinitiveRejection("GTIN not set up for WFS"), shipped()],
        reconcile=[None, None, None, shipped()],
    )
    account, order, _box, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id, "execute")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "FAILED" and ticket.result["error_message"] == "GTIN not set up for WFS"
    assert _holds(factory, order.id) == 0  # boxes back to 待创建
    dispatched: list[str] = []
    with factory() as s:
        _service(s, account, gateway, dispatched).recover(op.id, "7", "retry")
    assert dispatched == ["retry"] and _holds(factory, order.id) == 2
    run_operation(factory, gateway, op.id, "retry")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "SUCCEEDED" and ticket.result["submissions"] == 2
    assert gateway.kinds().count("create") == 2


def test_unknown_result_is_polled_ten_times_then_failed(factory):
    gateway = FakeWalmart(create=[ResultUnknown("WALMART_HTTP_504")])
    _account, order, _box, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id, "execute")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "RUNNING" and ticket.result["polling"]["count"] == 0
    for _ in range(POLL_MAX_ATTEMPTS):
        with factory() as s:
            t = s.get(WfsCreationTicket, ticket.id)
            polling = {**t.result["polling"], "next_at": datetime.now(UTC).isoformat()}
            t.result = {**t.result, "polling": polling}
            s.commit()
        run_operation(factory, gateway, op.id, "poll")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "FAILED" and ticket.error_code == "WFS_RESULT_TIMEOUT"
    assert _holds(factory, order.id) == 0
    assert gateway.kinds().count("create") == 1  # never re-sent blindly


def test_same_key_replays_and_changed_body_is_refused(factory):
    gateway = FakeWalmart()
    dispatched: list[str] = []
    with factory() as s:
        account, order, box, _lines = seed(s)
        svc = _service(s, account, gateway, dispatched)
        allocation = AllocationCommand(
            order_id=order.id,
            expected_version=order.version,
            expected_box_version=box.version,
            shipping_boxes=1,
            shipment_count=1,
            shipment_boxes=[1],
        )
        preview = svc.preview(allocation)
        key = uuid4()
        first = svc.confirm(_command(order, box, preview.preview_hash, account, (1,), key), "7")
        again = svc.confirm(_command(order, box, preview.preview_hash, account, (1,), key), "7")
        assert again.id == first.id and dispatched == ["execute"]
        changed = _command(order, box, preview.preview_hash, account, (1,), key)
        changed.its = True
        with pytest.raises(ApiError) as caught:
            svc.confirm(changed, "7")
        assert caught.value.details == {"reason": "IDEMPOTENCY_KEY_REUSED"}
        # The other box is still free; the stale preview hash is refused.
        with pytest.raises(ApiError) as caught:
            svc.confirm(_command(order, box, preview.preview_hash, account, (1,)), "7")
        assert caught.value.details == {"reason": "ALLOCATION_PREVIEW_CHANGED"}


def test_switched_off_refuses_before_holding_anything(factory):
    with factory() as s:
        account, order, box, _lines = seed(s)
        svc = _service(s, account, DisabledGateway(), [])
        allocation = AllocationCommand(
            order_id=order.id,
            expected_version=order.version,
            expected_box_version=box.version,
            shipping_boxes=2,
            shipment_count=1,
            shipment_boxes=[2],
        )
        preview = svc.preview(allocation)  # previewing is fine while switched off
        with pytest.raises(ApiError) as caught:
            svc.confirm(_command(order, box, preview.preview_hash, account), "7")
        assert caught.value.code == "WFS_EXECUTION_DISABLED"
        order_id = order.id
    assert _holds(factory, order_id) == 0


def test_worker_refuses_an_operation_without_the_confirmation_record(factory):
    gateway = FakeWalmart(create=[shipped()])
    _account, _order, _box, op, _ = _confirm(factory, gateway)
    with factory() as s:
        stored = s.get(WfsCreation, op.id)
        stored.snapshot = {k: v for k, v in stored.snapshot.items() if k != "confirmation"}
        s.commit()
    gateway.calls.clear()
    assert run_operation(factory, gateway, op.id, "execute") is False
    assert gateway.calls == []
    with factory() as s:
        kinds = s.scalars(
            select(WfsCreationEvent.kind).where(WfsCreationEvent.operation_id == op.id)
        ).all()
    assert "refused_unapproved" in kinds
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "QUEUED"


def test_domestic_changes_are_refused_while_boxes_are_on_a_shipment(factory):
    from app.modules.pmc_domestic.warehouse_schemas import CustomsCommand
    from app.modules.pmc_domestic.warehouse_service import WarehouseService

    account, order, _box, _op, _ = _confirm(factory, FakeWalmart())
    with factory() as s:
        with pytest.raises(ApiError) as caught:
            WarehouseService(s).command(
                order.id,
                "customs",
                CustomsCommand(
                    source_account_ref=account,
                    expected_version=order.version,
                    idempotency_key=uuid4(),
                    value=True,
                    reason="测试改报关",
                ),
                "fixture",
                frozenset({account}),
            )
    assert caught.value.details == {"reason": "WFS_BOXES_OCCUPIED"}


def test_task_finds_due_work_and_bootstrap_is_idempotent(factory):
    _account, _order, _box, op, _ = _confirm(factory, FakeWalmart())
    with factory() as s:
        account = s.get(WfsCreation, op.id).source_account_ref
        pending = creation_task.pending_operations(s, account, datetime.now(UTC))
        assert [(i, a) for i, a, _n in pending] == [(op.id, ["execute"])]
        assert creation_task.bootstrap(s, account) == ("created", "created")
        assert creation_task.bootstrap(s, account) == ("existing", "existing")
        interface, config = creation_task.interface_and_config(s, account)
        assert interface.handler_key == creation_task.HANDLER_KEY
        assert config.is_enabled and not config.schedule_enabled


def test_task_run_with_the_switch_off_fails_with_the_reason(factory):
    _account, _order, _box, op, _ = _confirm(factory, FakeWalmart())
    with Session(bind=factory.kw["bind"]) as s:
        account = s.get(WfsCreation, op.id).source_account_ref
        run = SimpleNamespace(
            id=uuid4(),
            provider="walmart",
            interface_key=creation_task.INTERFACE_KEY,
            source_account_ref=account,
            status="running",
            started_at=datetime.now(UTC),
            finished_at=None,
            error_code=None,
            error_message=None,
        )
        interface = SimpleNamespace(handler_key=creation_task.HANDLER_KEY)
        handler = creation_task.WfsCreationResultPollHandler(
            s, gateway=DisabledGateway(), factory=factory
        )
        s.commit = lambda: None  # the fake run is not a database row
        handler.execute(run, interface)
    assert run.status == "failed" and run.error_code == "WFS_CREATION_DISABLED"
    assert "没打开" in run.error_message
