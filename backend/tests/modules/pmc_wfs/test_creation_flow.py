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
from sqlalchemy.orm import sessionmaker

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
from tests.modules.pmc_wfs.test_creation_v3 import label_bytes

STORE_CODE = "HK9901"
ADDRESS = {
    "address_line1": "100 Test Way",
    "city": "Testville",
    "state_code": "CA",
    "postal_code": "90000",
    "country_code": "US",
}
PDF = label_bytes("SHIP001", [1, 2])


class FakeWalmart:
    """Scripted stand-in for ``WalmartCreationGateway``; records every call."""

    enabled = True
    reason = None
    mode = "batch"

    def __init__(self, *, create=None, reconcile=None):
        self.create_answers = list(create or [])
        self.reconcile_answers = list(reconcile or [])
        self.calls: list[tuple] = []

    def unused(self, order):
        return True

    def resolve(self, *args):
        pass

    def check(self, snapshot, action):
        pass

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
    return [{"shipment_id": sid, "fc": fc, "cartons": 2}]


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


def _service(session, account, gateway, dispatched, dispatch=None, task_check=None):
    """``task_check`` None skips the task-center readiness check (tests that do not register
    the task); pass ``creation_task.require_task_ready`` to exercise the real one."""
    reader = PendingReader(session, frozenset({account}), None)
    if dispatch is None:

        def dispatch(ident, action):
            dispatched.append(action)

    return CreationService(reader, gateway, dispatch, task_check or (lambda s, a: None))


def _register(session, account, schedule=True):
    """Register the task as the deploy script does; launch turns the 3-minute schedule on."""
    creation_task.bootstrap(session, account)
    _interface, config = creation_task.interface_and_config(session, account)
    config.schedule_enabled = schedule
    session.commit()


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


def _confirm(factory, gateway, boxes=(2,), dispatch=None, register=False, formal_fixture=False):
    """Seed one packing order (2 boxes, 4 + 6 pcs), preview and confirm; returns ids.

    ``register`` registers the task-center task for the account first, schedule on, and
    confirms through the real readiness check; ``dispatch`` replaces the recording dispatcher
    (e.g. the real one)."""
    dispatched: list[str] = []
    with factory() as s:
        account, order, box, _lines = seed(s)
        if formal_fixture:
            order.business_test = False
            s.flush()
        check = None
        if register:
            _register(s, account)
            # Task registration is tested separately from consumer freshness.
            check = None
        svc = _service(s, account, gateway, dispatched, dispatch, check)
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


def test_batch_print_is_atomic_and_does_not_call_walmart(factory):
    from app.modules.pmc_wfs.creation_schemas import LabelRef

    gateway = FakeWalmart(create=[shipped()], reconcile=[None, shipped()])
    account, _, _, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id, "execute")
    gateway.calls.clear()
    valid = LabelRef(operation_id=op.id, shipment_id="SHIP001")
    absent = LabelRef(operation_id=op.id, shipment_id="MISSING")
    with factory() as session:
        svc = _service(session, account, gateway, [])
        with pytest.raises(ApiError):
            svc.batch_labels([valid, absent], "7")
        assert svc.read(op.id).tickets[0].shipments[0].prints == 0
        assert svc.batch_labels([valid], "7").startswith(b"%PDF")
    with factory() as session:
        assert (
            _service(session, account, gateway, []).read(op.id).tickets[0].shipments[0].prints == 1
        )
    assert not gateway.calls


def _key(factory, ident):
    with factory() as s:
        return s.get(WfsCreation, ident).idempotency_key


def test_rejection_never_resends(factory):
    gateway = FakeWalmart(
        create=[DefinitiveRejection("GTIN not set up for WFS"), shipped()],
        reconcile=[None, None, None, shipped()],
    )
    account, order, _box, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id, "execute")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.result["delivery_state"] == "REJECTED"
    assert _holds(factory, order.id) == 2
    with factory() as session, pytest.raises(ApiError):
        _service(session, account, gateway, []).recover(op.id, "7", "retry")
    assert gateway.kinds().count("create") == 1


def test_unknown_result_is_polled_ten_times_then_review(factory):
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
    assert ticket.state == "UNKNOWN" and ticket.error_code == "WFS_REVIEW_REQUIRED"
    assert _holds(factory, order.id) == 2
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


def test_preflight_failure_can_retry_once(factory):
    class Broken(FakeWalmart):
        blocked = False

        def validate(self, snapshot):
            if self.blocked:
                raise ApiError(code="WFS_WRITE_PAUSED", status_code=503)

    gateway = Broken(create=[shipped()])
    account, order, _, op, _ = _confirm(factory, gateway)
    gateway.blocked = True
    run_operation(factory, gateway, op.id)
    (ticket,) = _tickets(factory, op.id)
    assert ticket.result["delivery_state"] == "NOT_SENT_PROVEN"
    assert _holds(factory, order.id) == 0
    gateway.blocked = False
    with factory() as session:
        _service(session, account, gateway, []).recover(op.id, "7", "retry")
    run_operation(factory, gateway, op.id, "retry")
    assert gateway.kinds().count("create") == 1
    assert _holds(factory, order.id) == 2


# ----- 任务中心真实运行（#413 审核 P1-1 / P2-1）---------------------------------------------


@pytest.fixture
def task_center(factory, monkeypatch):
    """The real dispatcher and the real task-center execution, on this module's database.

    Celery is not running here: ``dispatch_sync_run`` only records the run id, and the test
    executes the queued run itself with ``SyncRunExecutionService`` (as the worker would)."""
    import app.db.session as db_session
    from app.modules.integration_sync import execution, tasks
    from app.modules.pmc_wfs import gateway as gateway_module

    queued: list = []
    monkeypatch.setattr(tasks, "dispatch_sync_run", queued.append)
    monkeypatch.setattr(execution, "get_session_factory", lambda: factory)
    monkeypatch.setattr(db_session, "get_session_factory", lambda: factory)
    state = SimpleNamespace(queued=queued, run_ids=[], gateway=None)
    monkeypatch.setattr(gateway_module, "get_creation_gateway", lambda: state.gateway)

    def dispatch(ident, action):
        state.run_ids.append(creation_task.dispatch_creation(ident, action, factory=factory))

    state.dispatch = dispatch
    return state


def _execute(factory, run_id):
    from app.modules.integration_sync.execution import SyncRunExecutionService
    from app.modules.integration_sync.models import IntegrationSyncRun

    with factory() as s:
        SyncRunExecutionService(s).execute(run_id)
    with factory() as s:
        return s.get(IntegrationSyncRun, run_id)


def test_confirm_queues_a_real_run_and_the_task_center_creates_the_shipment(factory, task_center):
    from app.modules.integration_sync.models import IntegrationSyncRun

    gateway = FakeWalmart(create=[shipped(fc="ATL1")])
    task_center.gateway = gateway
    _account, _order, _box, op, _ = _confirm(
        factory, gateway, dispatch=task_center.dispatch, register=True
    )
    (run_id,) = task_center.run_ids
    assert run_id is not None, "确认创建没有建出任务中心的立即运行"
    assert task_center.queued == [run_id]
    with factory() as s:
        run = s.get(IntegrationSyncRun, run_id)
        assert (run.status, run.trigger_type) == ("queued", "manual")
        assert run.interface_key == creation_task.INTERFACE_KEY
    run = _execute(factory, run_id)
    assert run.status == "succeeded", (run.error_code, run.error_message)
    assert (run.work_items_total, run.work_items_succeeded) == (1, 1)
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "SUCCEEDED" and ticket.inbound_order_id.startswith(f"PMC-{STORE_CODE}-")
    assert "create" in gateway.kinds()


def test_task_center_refuses_a_backfill_of_the_creation_task(factory, task_center):
    from app.modules.integration_sync.models import IntegrationSyncRun
    from app.modules.integration_sync.schemas import BackfillRequest
    from app.modules.integration_sync.service import IntegrationSyncService

    gateway = FakeWalmart()
    task_center.gateway = gateway
    account, _order, _box, op, _ = _confirm(
        factory, gateway, dispatch=task_center.dispatch, register=True
    )
    (run_id,) = task_center.run_ids
    now = datetime.now(UTC)
    with factory() as s:
        _interface, config = creation_task.interface_and_config(s, account)
        with pytest.raises(ApiError) as caught:
            IntegrationSyncService(s).create_backfill_run(
                config.id,
                BackfillRequest(
                    reason="测试补数据", window_start=now - timedelta(days=1), window_end=now
                ),
                actor_ref="fixture",
                request_id=f"fixture:{uuid4()}",
                account_refs=frozenset({account}),
            )
        assert caught.value.code == "WFS_CREATION_BACKFILL_NOT_SUPPORTED"
        # A backfill row that reached the queue anyway is refused by the execution path too.
        s.get(IntegrationSyncRun, run_id).trigger_type = "backfill"
        s.commit()
    gateway.calls.clear()
    run = _execute(factory, run_id)
    assert (run.status, run.error_code) == ("failed", "SYNC_TRIGGER_NOT_EXECUTABLE")
    assert "create" not in gateway.kinds()
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "QUEUED"


def test_unregistered_task_records_why_no_run_was_queued(factory, task_center):
    gateway = FakeWalmart()
    task_center.gateway = gateway
    _account, _order, _box, op, _ = _confirm(factory, gateway, dispatch=task_center.dispatch)
    assert task_center.run_ids == [None] and task_center.queued == []
    with factory() as s:
        (event,) = s.scalars(
            select(WfsCreationEvent).where(
                WfsCreationEvent.operation_id == op.id,
                WfsCreationEvent.kind == "waiting_task_center",
            )
        )
        assert event.evidence == {"action": "execute", "code": "WFS_CREATION_TASK_NOT_REGISTERED"}


# ----- 终审（#413）：回查失败不算「没有」；任务中心没准备好不让建 -------------------------------


def _make_poll_due(factory, ticket_id):
    with factory() as s:
        t = s.get(WfsCreationTicket, ticket_id)
        t.result = {
            **t.result,
            "polling": {**t.result["polling"], "next_at": datetime.now(UTC).isoformat()},
        }
        s.commit()


def test_failed_read_backs_never_count_fail_or_free_the_boxes(factory):
    errors = [ResultUnknown("WALMART_HTTP_429") for _ in range(POLL_MAX_ATTEMPTS + 2)]
    gateway = FakeWalmart(
        create=[ResultUnknown("WALMART_HTTP_504")],
        reconcile=[None, *errors, shipped(sid="SHIP-LATE", fc="ATL1")],  # first = pre-check
    )
    _account, order, _box, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id, "execute")
    (ticket,) = _tickets(factory, op.id)
    for _ in range(POLL_MAX_ATTEMPTS + 2):
        _make_poll_due(factory, ticket.id)
        run_operation(factory, gateway, op.id, "poll")
    (ticket,) = _tickets(factory, op.id)
    polling = ticket.result["polling"]
    assert ticket.state == "RUNNING", "查询接口出错不能判失败"
    assert (polling["count"], polling["errors"]) == (0, POLL_MAX_ATTEMPTS + 2)
    assert polling["last_error"] == "WALMART_HTTP_429"
    assert _holds(factory, order.id) == 2, "无法确认结果时不能放箱子"
    # Walmart answers again and the shipment was there all along: no second create.
    _make_poll_due(factory, ticket.id)
    run_operation(factory, gateway, op.id, "poll")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "SUCCEEDED" and "SHIP-LATE" in ticket.result["shipments"]
    assert gateway.kinds().count("create") == 1
    with factory() as s:
        kinds = list(
            s.scalars(select(WfsCreationEvent.kind).where(WfsCreationEvent.operation_id == op.id))
        )
    assert kinds.count("poll_query_failed") == POLL_MAX_ATTEMPTS + 2


def test_confirm_is_refused_until_the_task_schedule_is_on(factory):
    gateway = FakeWalmart()
    dispatched: list[str] = []
    with factory() as s:
        account, order, box, _lines = seed(s)
        svc = _service(s, account, gateway, dispatched, task_check=creation_task.require_task_ready)
        allocation = AllocationCommand(
            order_id=order.id,
            expected_version=order.version,
            expected_box_version=box.version,
            shipping_boxes=2,
            shipment_count=1,
            shipment_boxes=[2],
        )
        preview = svc.preview(allocation)
        for registered in (False, True):  # not registered; registered with the schedule off
            if registered:
                _register(s, account, schedule=False)
            with pytest.raises(ApiError) as caught:
                svc.confirm(_command(order, box, preview.preview_hash, account, (2,)), "7")
            assert caught.value.code == "WFS_CREATION_TASK_NOT_READY"
            assert caught.value.status_code == 503
        order_id = order.id
        assert (
            s.scalar(
                select(func.count())
                .select_from(WfsCreation)
                .where(WfsCreation.order_id == order_id)
            )
            == 0
        )
    assert _holds(factory, order_id) == 0 and dispatched == []
    with factory() as s:
        assert "定时没打开" in (creation_task.task_not_ready(s, account) or "")


def test_task_needs_recent_consumer_evidence(factory):
    with factory() as s:
        account, *_ = seed(s)
        _register(s, account)
        assert creation_task.task_not_ready(s, account)
        _, config = creation_task.interface_and_config(s, account)
        config.schedule_cron = "*/5 * * * *"
        s.commit()
        assert "三分钟" in creation_task.task_not_ready(s, account)


def test_ticket_stuck_inside_create_joins_the_read_back(factory):
    """P3-1: the worker died inside the create call; the ticket must not stay 提交中 forever."""
    gateway = FakeWalmart(reconcile=[ResultUnknown("WALMART_HTTP_503")])
    _account, order, _box, op, _ = _confirm(factory, gateway)
    (ticket,) = _tickets(factory, op.id)
    with factory() as s:  # what a run that died after claiming the ticket leaves behind
        t = s.get(WfsCreationTicket, ticket.id)
        t.state = "RUNNING"
        t.inbound_order_id = f"PMC-{STORE_CODE}-20261209-99"
        t.result = {
            **t.result,
            "submissions": 1,
            "attempt": str(uuid4()),
            "started_at": (datetime.now(UTC) - timedelta(minutes=11)).isoformat(),
        }
        s.commit()
    assert creation_task.due_actions(_tickets(factory, op.id), datetime.now(UTC)) == ["reconcile"]
    run_operation(factory, gateway, op.id, "reconcile")
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "RUNNING" and ticket.result["polling"]["count"] == 0
    assert _holds(factory, order.id) == 2
    assert "create" not in gateway.kinds()


def _expire_and_recover(factory, run_id, *, recover=True):
    from app.modules.integration_sync.models import IntegrationSyncLock as Lock
    from app.modules.integration_sync.scheduler import IntegrationSchedulerService

    with factory() as session:
        lock = session.scalar(select(Lock).where(Lock.run_id == run_id).with_for_update())
        now = session.scalar(select(func.clock_timestamp()))
        lock.acquired_at = now - timedelta(minutes=10)
        lock.heartbeat_at = now - timedelta(minutes=9)
        lock.expires_at = now - timedelta(seconds=2)
        session.commit()
    if recover:
        with factory() as session:
            assert run_id in IntegrationSchedulerService(session).recover_expired_runs()


@pytest.mark.parametrize(
    "stage,phase",
    [
        *(
            (stage, phase)
            for stage in ("live", "expired", "reaped", "takeover")
            for phase in ("before_heartbeat", "after_heartbeat")
        ),
        ("expired", "after_precheck"),
        ("ledger_busy", "inside_call"),
        ("natural_expiry", "inside_call"),
        ("ledger_expiry", "inside_call"),
        ("response_expiry", "inside_call"),
    ],
)
def test_g05_send_and_b06_paused(factory, task_center, monkeypatch, phase, stage):
    """Pause on either side of heartbeat. Only the transport is synthetic."""
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from app.modules.integration_sync.models import (
        IntegrationSyncLock as Lock,
    )
    from app.modules.integration_sync.models import (
        IntegrationSyncRunWorkItem,
    )
    from app.modules.walmart_scf.persistence import DbAuditSink, DbWriteLedger, WalmartCallAudit
    from tests.modules.pmc_wfs import test_creation_walmart as w

    def two_boxes(session):
        account, order, box, lines = seed_original(session)
        for line in lines:
            line.units_per_box = 5
        session.commit()
        return account, order, box, lines

    seed_original = seed
    monkeypatch.setattr(sys.modules[__name__], "seed", two_boxes)
    monkeypatch.setitem(
        w.walmart_gateway_routes.STORE_ROUTES, STORE_CODE, (STORE_CODE, "192.0.2.1")
    )
    monkeypatch.setenv("WFS_CREATION_MODE", "off")
    monkeypatch.setenv("WFS_V3_EXCLUSIVE", "0")
    monkeypatch.setenv("WFS_V3_LABELS", "0")
    monkeypatch.setattr(creation_task, "require_task_ready", lambda *_: None)
    calls = []

    class Transport:
        def execute(self, *, store_code, request, **kw):
            assert store_code == STORE_CODE
            if request.method == "GET":
                calls.append("GET")
                return w.WalmartResult(200, {"payload": []})
            if "label" in request.path:
                calls.append("LABEL")
                return w.WalmartResult(200, None, content_type="application/pdf", pdf=PDF)
            calls.append("CREATE")
            if stage == "response_expiry":
                with factory() as probe:
                    probe.execute(select(func.pg_sleep(1.1)))
            return w.WalmartResult(
                200,
                {
                    "payload": [
                        {
                            "inboundOrderId": request.body["inboundOrderId"],
                            "shipmentId": "SHIP001",
                            "shipNodeName": "ATL1",
                            "shipmentItems": [{"itemQty": 10, "vendorPackQty": 5}],
                        }
                    ]
                },
            )

    client = w.WalmartClient(
        w.reviewed_registry(), allowed_stores=frozenset({STORE_CODE}), gateway=Transport()
    )

    def ledger_factory():
        session = factory()
        session.execute(sa.text("SET LOCAL lock_timeout='250ms'"))
        return session

    ledger = DbWriteLedger(ledger_factory)
    if stage == "ledger_expiry":
        original_begin = ledger.begin

        def delayed_begin(*args, **kwargs):
            original_begin(*args, **kwargs)
            with factory() as probe:
                probe.execute(select(func.pg_sleep(1.1)))

        monkeypatch.setattr(ledger, "begin", delayed_begin)

    public = w.WalmartGateway(
        client,
        audit=DbAuditSink(factory),
        ledger=ledger,
        protected_non_get=True,
        delegated_stores=frozenset({STORE_CODE}),
    )
    gw = w.WalmartCreationGateway(public, store_map={"fixture-store": STORE_CODE}, factory=factory)
    monkeypatch.setattr(gw, "store_code", lambda snap: STORE_CODE)
    task_center.gateway = gw
    _, order, _, op, _ = _confirm(
        factory, gw, dispatch=task_center.dispatch, register=True, formal_fixture=True
    )
    (old,) = task_center.run_ids
    initial_process = creation_task.WfsCreationResultPollHandler._process
    ready, release = Event(), Event()

    def pause_new(handler, run):
        if run.id != old:
            ready.set()
            assert release.wait(10)
        return initial_process(handler, run)

    monkeypatch.setattr(creation_task.WfsCreationResultPollHandler, "_process", pause_new)
    taken = []

    def pause():
        if stage in ("live", "ledger_busy"):
            return
        if stage in ("natural_expiry", "ledger_expiry", "response_expiry"):
            with factory() as session:
                lock = session.scalar(select(Lock).where(Lock.run_id == old).with_for_update())
                # Pin both ends of this one-second fixture to the database clock.
                now = session.scalar(select(func.clock_timestamp()))
                lock.acquired_at = min(lock.acquired_at, now)
                lock.expires_at = now + timedelta(seconds=1)
                session.commit()
            return
        _expire_and_recover(factory, old, recover=stage != "expired")
        if stage == "takeover":
            task_center.gateway = FakeWalmart()
            new = creation_task.dispatch_creation(op.id, "execute", factory=factory)
            future = pool.submit(_execute, factory, new)
            taken.append((new, future))
            assert ready.wait(10)

    if phase == "after_precheck":
        original_get = gw.reconcile

        def after_get(*args):
            response = original_get(*args)
            pause()
            return response

        monkeypatch.setattr(gw, "reconcile", after_get)

    blocked = []
    original_call = public.call

    def inside(store, key, **kw):
        if key != "wfs_inbound_shipment_create":
            return original_call(store, key, **kw)
        # Observe lock conflict from a separate connection, never wait for
        # recovery synchronously while the sender holds both rows.
        with factory() as probe:
            for model, condition in (
                (Lock, Lock.run_id == old),
                (creation_task.IntegrationSyncRun, creation_task.IntegrationSyncRun.id == old),
            ):
                with pytest.raises(sa.exc.OperationalError) as exc:
                    probe.scalar(select(model).where(condition).with_for_update(nowait=True))
                assert exc.value.orig.sqlstate == "55P03"
                probe.rollback()
                blocked.append(model.__name__)
            if stage == "ledger_busy":
                probe.execute(sa.text("LOCK TABLE integration_walmart_write_ledger IN SHARE MODE"))
            if stage == "natural_expiry":
                probe.execute(select(func.pg_sleep(1.1)))
                assert probe.scalar(
                    select(Lock.expires_at < func.clock_timestamp()).where(Lock.run_id == old)
                )
                from app.modules.integration_sync.scheduler import IntegrationSchedulerService

                assert old not in IntegrationSchedulerService(probe).recover_expired_runs()
            return original_call(store, key, **kw)

    monkeypatch.setattr(public, "call", inside)
    original_create = gw.create

    def create(*args):
        if phase == "before_heartbeat":
            pause()
        else:
            original_fence = gw.write_fence

            def after():
                pause()
                return original_fence()

            gw.write_fence = after
        return original_create(*args)

    monkeypatch.setattr(gw, "create", create)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            run = _execute(factory, old)
            if stage == "takeover":
                with factory() as session:
                    assert session.scalar(select(Lock.run_id)) == taken[0][0]
        finally:
            release.set()
        if taken:
            assert taken[0][1].result(timeout=10).status == "succeeded"
    (ticket,) = _tickets(factory, op.id)
    outcome = ledger.status("create:" + ticket.inbound_order_id)
    assert _holds(factory, order.id) == 2
    with factory() as session:
        work = session.scalar(
            select(IntegrationSyncRunWorkItem).where(IntegrationSyncRunWorkItem.run_id == old)
        )
        creates = session.scalar(
            select(func.count())
            .select_from(WalmartCallAudit)
            .where(WalmartCallAudit.idempotency_key == "create:" + ticket.inbound_order_id)
        )
        events = list(
            session.scalars(
                select(WfsCreationEvent.kind).where(WfsCreationEvent.operation_id == op.id)
            )
        )
    print(
        f"{stage} {phase} GET={calls.count('GET')} CREATE={calls.count('CREATE')} "
        f"LABEL={calls.count('LABEL')} ledger={outcome} ticket={ticket.state}/{ticket.error_code} "
        f"run={run.status}/{run.error_code} item={work.status} holds=2 "
        f"new_success={bool(taken)} blocked_rows={len(blocked)}"
    )
    if stage in ("live", "ledger_busy", "natural_expiry"):
        assert len(blocked) == 2
    if stage in ("ledger_expiry", "response_expiry"):
        assert len(blocked) == 2
        assert run.status == work.status == "failed" and run.error_code == "SYNC_LOCK_LEASE_EXPIRED"
        assert ticket.state == "RUNNING" and ticket.error_code is None
        assert outcome == "attempting"
        expected = stage == "response_expiry"
        assert calls == (["GET", "CREATE"] if expected else ["GET"])
        assert creates == int(expected)
    elif stage == "natural_expiry":
        assert run.status == work.status == "failed" and run.error_code == "SYNC_LOCK_LEASE_EXPIRED"
        assert ticket.state == "RUNNING" and ticket.error_code is None
        assert calls == ["GET"] and outcome is None and creates == 0
    elif stage == "ledger_busy":
        assert calls == ["GET"] and outcome is None
        assert ticket.state == "RUNNING" and ticket.error_code == "WFS_RESULT_UNKNOWN"
    elif stage == "live":
        assert outcome == "ok" and creates == 2
        assert run.status == work.status == "succeeded" and ticket.state == "SUCCEEDED"
        assert ticket.error_code is None
        assert calls == ["GET", "CREATE", "LABEL"]
        assert _tickets(factory, op.id)[0].result["labels"]["SHIP001"]["state"] == "READY"
        print("B06 automatic GET=1 CREATE=1 LABEL=1 PDF=READY")
    else:
        assert calls == ["GET"] and outcome is None and creates == 0
        assert (
            run.status == work.status == "failed"
            and run.error_code == work.error_code == "SYNC_LOCK_LEASE_EXPIRED"
        )
        assert (
            ticket.state == "RUNNING"
            and ticket.error_code is None
            and not ticket.result.get("polling")
        )
        assert not {"polling_started", "succeeded", "labels", "ledger_conflict"}.intersection(
            events
        )


@pytest.mark.parametrize("exception", [False, True])
def test_g05_stale_terminal_commit(factory, task_center, monkeypatch, exception):
    task_center.gateway = FakeWalmart()
    _, _, _, op, _ = _confirm(
        factory, task_center.gateway, dispatch=task_center.dispatch, register=True
    )
    (old,) = task_center.run_ids

    def recover_before_terminal(session, account, now):
        _expire_and_recover(factory, old)
        if exception:
            raise ValueError
        return []

    monkeypatch.setattr(creation_task, "pending_operations", recover_before_terminal)
    run = _execute(factory, old)
    assert (run.status, run.error_code) == ("failed", "SYNC_LOCK_LEASE_EXPIRED")
    assert _tickets(factory, op.id)[0].state == "QUEUED"
    print(f"exception={exception} run=failed/SYNC_LOCK_LEASE_EXPIRED ticket=QUEUED CREATE=0")


def test_g05_connection_exit_releases_both_rows(factory, task_center, monkeypatch):
    import subprocess
    import sys

    from app.modules.integration_sync.models import IntegrationSyncLock as Lock

    task_center.gateway = FakeWalmart()
    _, _, _, op, _ = _confirm(
        factory, task_center.gateway, dispatch=task_center.dispatch, register=True
    )
    (old,) = task_center.run_ids

    def simulate_exit(handler, run):
        # A terminated DB client must release both rows without a final COMMIT.
        code = """
import os,sys,psycopg
from uuid import UUID
conn=psycopg.connect(sys.stdin.readline().strip(),connect_timeout=3)
ident=UUID(sys.stdin.readline().strip())
conn.execute("SET LOCAL lock_timeout='2s'")
for table,column in [('gov_integration_sync_locks','run_id'),('gov_integration_sync_runs','id')]:
    assert conn.execute(f"SELECT 1 FROM {table} WHERE {column}=%s FOR UPDATE",(ident,)).fetchone()
os._exit(17)
"""
        url = factory.kw["bind"].url.set(drivername="postgresql")
        result = subprocess.run(
            [sys.executable, "-c", code],
            input=url.render_as_string(hide_password=False) + "\n" + str(run.id) + "\n",
            text=True,
            capture_output=True,
            timeout=8,
            check=False,
        )
        assert result.returncode == 17
        with factory() as session:
            assert session.scalar(select(Lock.run_id).with_for_update(nowait=True)) == old
            handler.lease.guard(session)
        _expire_and_recover(factory, old)
        handler.lease.beat()

    monkeypatch.setattr(creation_task.WfsCreationResultPollHandler, "_process", simulate_exit)
    run = _execute(factory, old)
    assert run.status == "failed" and run.error_code == "SYNC_LOCK_LEASE_EXPIRED"
    assert _tickets(factory, op.id)[0].state == "QUEUED"
    print("owner connection exit released run+lease; recovered=failed CREATE=0")


@pytest.mark.parametrize("revoke", ["token", "run"])
def test_g05_same_run_revoked_before_deadline(factory, task_center, monkeypatch, revoke):
    from app.modules.integration_sync.models import IntegrationSyncLock as Lock

    task_center.gateway = FakeWalmart()
    _, _, _, op, _ = _confirm(
        factory, task_center.gateway, dispatch=task_center.dispatch, register=True
    )
    (old,) = task_center.run_ids
    seen = []

    def revoke_now(handler, run):
        with factory() as other:
            lock = other.scalar(select(Lock).where(Lock.run_id == old).with_for_update())
            if revoke == "token":
                lock.lock_token_hash = "0" * 64
            else:
                record = other.get(creation_task.IntegrationSyncRun, old)
                record.status = "failed"
                record.error_code = "SYNC_LOCK_LEASE_EXPIRED"
                record.finished_at = datetime.now(UTC)
            deadline = lock.expires_at
            other.commit()
        with pytest.raises(creation_task.LeaseLost):
            handler.lease.beat()
        with factory() as other:
            assert other.scalar(select(Lock.expires_at).where(Lock.run_id == old)) == deadline
        seen.append(True)
        handler.lease.beat()

    monkeypatch.setattr(creation_task.WfsCreationResultPollHandler, "_process", revoke_now)
    run = _execute(factory, old)
    assert seen == [True] and run.status == "failed"
    assert _tickets(factory, op.id)[0].state == "QUEUED"
    print(f"{revoke} revoked, lease not renewed, CREATE=0 status={run.status}/{run.error_code}")


def test_pmc_alternate_create_key_cannot_replay_unknown_order(factory, monkeypatch):
    from app.integrations.walmart.gateway import Actor, GatewayError
    from app.modules.walmart_scf.persistence import DbAuditSink, DbWriteLedger
    from tests.modules.pmc_wfs import test_creation_walmart as w

    monkeypatch.setitem(
        w.walmart_gateway_routes.STORE_ROUTES, STORE_CODE, (STORE_CODE, "192.0.2.1")
    )
    attempts, receipts = [], []

    class Receiver:
        def execute(self, *, request, **kwargs):
            attempts.append(request.body["inboundOrderId"])
            receipts.append(uuid4())  # Even identical requests create a fresh order.
            raise TimeoutError

    ledger = DbWriteLedger(factory)
    api = w.WalmartGateway(
        w.WalmartClient(
            w.reviewed_registry(), allowed_stores=frozenset({STORE_CODE}), gateway=Receiver()
        ),
        audit=DbAuditSink(factory),
        ledger=ledger,
        protected_non_get=True,
        delegated_stores=frozenset({STORE_CODE}),
    )
    operation = "wfs_inbound_shipment_create"
    order = "PMC-" + uuid4().hex[:20]
    key = "create:" + order

    def send(candidate):
        api.call(
            STORE_CODE,
            operation,
            actor=Actor.system("pmc-wfs-creation", operations={operation}),
            body=w.inbound_order(order, w.snapshot(), w.ALLOCATION),
            approval_ref=w.snapshot()["approval_ref"],
            idempotency_key=candidate,
            write_guard=lambda: 60.0,
        )

    with pytest.raises(GatewayError):
        send(key)
    assert ledger.status(key) == "unknown"
    for candidate, code in (
        (key, "WALMART_WRITE_PENDING_REVIEW"),
        (key + "X", "WALMART_WRITE_IDEMPOTENCY_MISMATCH"),
    ):
        with pytest.raises(GatewayError) as error:
            send(candidate)
        assert error.value.code == code
    assert ledger.status(key) == "unknown" and ledger.status(key + "X") is None
    assert attempts == [order] and len(receipts) == 1
    print("attempts=1 independent_receipts=1 ledger=unknown alternate_ledger=None")


def test_accepted_then_local_commit_fails_recovers_original_ticket(factory):
    """B07: lose the business transaction after a successful platform response."""
    gateway = FakeWalmart(create=[shipped()], reconcile=[None, shipped()])
    _, order, _, op, _ = _confirm(factory, gateway)

    def fail_business_commit(session):
        if any(isinstance(e, WfsCreationEvent) and e.kind == "succeeded" for e in session.new):
            session.flush()
            raise RuntimeError("synthetic business commit failure")

    sa.event.listen(factory, "before_commit", fail_business_commit)
    try:
        with pytest.raises(RuntimeError, match="synthetic business commit failure"):
            run_operation(factory, gateway, op.id)
    finally:
        sa.event.remove(factory, "before_commit", fail_business_commit)

    (failed,) = _tickets(factory, op.id)
    assert failed.state == "RUNNING" and failed.result["submissions"] == 1
    assert _holds(factory, order.id) == 2
    with factory() as session:
        ticket = session.get(WfsCreationTicket, failed.id)
        ticket.result = {
            **ticket.result,
            "started_at": (datetime.now(UTC) - timedelta(minutes=11)).isoformat(),
        }
        session.commit()
    run_operation(factory, gateway, op.id, "execute")
    run_operation(factory, gateway, op.id, "reconcile")
    (done,) = _tickets(factory, op.id)
    assert (done.id, done.inbound_order_id) == (failed.id, failed.inbound_order_id)
    assert done.state == "SUCCEEDED" and _holds(factory, order.id) == 2
    assert gateway.kinds().count("create") == 1
    assert gateway.calls[-1] == ("reconcile", failed.inbound_order_id)


def test_manual_readback_while_scheduled_response_is_in_flight(factory, monkeypatch):
    """C04: a delayed empty response must not overwrite the newer manual success."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    gateway = FakeWalmart(create=[ResultUnknown()])
    _, order, _, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id)
    (ticket,) = _tickets(factory, op.id)
    _make_poll_due(factory, ticket.id)
    entered, resume = Event(), Event()

    def readback(number, snapshot):
        assert number == ticket.inbound_order_id
        if entered.is_set():
            return shipped()
        entered.set()
        assert resume.wait(10)
        return None

    monkeypatch.setattr(gateway, "reconcile", readback)
    with ThreadPoolExecutor(max_workers=1) as pool:
        poll = pool.submit(run_operation, factory, gateway, op.id, "poll")
        try:
            assert entered.wait(10)
            run_operation(factory, gateway, op.id, "reconcile")
        finally:
            resume.set()
        poll.result(timeout=10)
    (done,) = _tickets(factory, op.id)
    assert done.state == "SUCCEEDED" and "polling" not in done.result
    assert _holds(factory, order.id) == 2 and gateway.kinds().count("create") == 1
    with factory() as session:
        events = session.scalars(
            select(WfsCreationEvent.kind).where(WfsCreationEvent.operation_id == op.id)
        ).all()
        assert events.count("succeeded") == 1


def test_shipping_address_scope_and_reuse(factory):
    from pydantic import ValidationError

    from app.modules.pmc_wfs import shipping_addresses as a

    with factory() as db:
        db.add(
            a.Store(
                source_account_ref="acct",
                platform_code_raw="10008",
                store_id="S1",
                synced_at=datetime.now(UTC),
            )
        )
        db.commit()
        reader = PendingReader(db, frozenset({"acct"}), frozenset({"S1"}))
        fields = dict(
            source_account_ref="acct",
            store_id="S1",
            address_line1=" 20 Main St ",
            address_line2="Unit B",
            city="Boston",
            state_code="MA",
            postal_code="02111",
        )
        body = a.NewAddress(**fields)
        item = a.add(reader, body, "user", "r1")
        assert (
            a.add(reader, body.model_copy(update={"address_line1": "20 MAIN ST"}), "user", "r2")
            == item
        )
        assert a.candidates(reader, "acct", "S1", "02111").items == [item]
        assert item.address.address_line2 == "Unit B" and item.use_count == 0
        cmd = SimpleNamespace(
            source_account_ref="acct", return_address=item.address, address_id=item.address_id
        )
        a.verify_selection(reader, "S1", cmd)
        cmd.return_address = item.address.model_copy(update={"address_line2": None})
        with pytest.raises(ApiError):
            a.verify_selection(reader, "S1", cmd)
        with pytest.raises(ApiError):
            a.candidates(reader, "acct", "S2")
        with pytest.raises(ValidationError):
            a.NewAddress(**{**fields, "postal_code": ""})


def test_archive_usage(factory, monkeypatch, tmp_path):
    import hashlib
    import json

    from app.modules.pmc_wfs import address_archive as archive
    from app.modules.pmc_wfs import shipping_addresses as a

    job = SimpleNamespace(
        status="succeeded",
        store_id="S7",
        store_code="MOCK7",
        source_account_ref="arch",
        run_id="test_archive_7",
        files_verified=2,
        finished_at=datetime.now(UTC),
    )
    monkeypatch.setattr(archive, "reviewed_store_id_map", lambda: {"S7": "MOCK7"})
    root = tmp_path / job.store_code / job.run_id
    (root / "raw").mkdir(parents=True)
    name = "raw/inbound_shipments.jsonl"
    row = dict(
        shipmentId="X",
        createdDate="2026-01-01T00:00:00Z",
        returnAddress=dict(
            addressLine1="10 Main St",
            addressLine2="Apt 3",
            city="Boston",
            stateCode="MA",
            postalCode="02111",
            countryCode="US",
        ),
    )
    bad = {**row, "shipmentId": "BAD", "returnAddress": {"city": "Boston"}}
    data = json.dumps(dict(params={"limit": 10}, body={"payload": [row, bad]})).encode()
    (root / name).write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    m = dict(
        manifest_version=2,
        auth_failed=False,
        credential_files_read=0,
        status="SUCCESS",
        endpoints_requested=["inbound_shipments"],
        endpoints={"inbound_shipments": {"rows": 2, "status": "SUCCESS"}},
        files={name: {"sha256": digest}},
        store_code="MOCK7",
        store_id="S7",
        source_account_ref="arch",
        run_id=job.run_id,
    )
    manifest = json.dumps(m).encode()
    (root / "manifest.json").write_bytes(manifest)
    (root / "SHA256SUMS").write_text(
        digest + "  " + name + "\n" + hashlib.sha256(manifest).hexdigest() + "  manifest.json\n"
    )
    with factory() as db:
        db.add(
            a.Store(
                source_account_ref="arch",
                platform_code_raw="10008",
                store_id="S7",
                synced_at=datetime.now(UTC),
            )
        )
        db.commit()
        reader = PendingReader(db, frozenset({"arch"}), None)
        for _ in range(2):
            archive.project(db, job, tmp_path)
            db.commit()
        result = a.candidates(reader, "arch", "S7")
        assert result.total == 1 and result.items[0].use_count == 1
        assert result.items[0].address.address_line2 == "Apt 3"
        (root / name).write_bytes(b"invalid")
        archive.after_archive(
            db, SimpleNamespace(**vars(job), operations=["inbound_shipments"]), tmp_path
        )
        assert a.candidates(reader, "arch", "S7") == result


def test_wfs_address_migration_roundtrip():
    url = admin_url()
    database = create_database(url, "wfs_addr")
    try:
        for command, target in (
            # Roll back the address revision without crossing the forward-only 0156.
            ("upgrade", "20261226_0152_wfs_address"),
            ("downgrade", "20261226_0151_types_small"),
            ("upgrade", "head"),
        ):
            result = _alembic(url, database, target, command)
            assert result.returncode == 0, result.stderr
    finally:
        drop_database(url, database)


def test_concurrent_address_save_and_failed_audit(factory):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.modules.pmc_wfs import shipping_addresses as a

    body = a.NewAddress(
        source_account_ref="scope1",
        store_id="S9",
        address_line1="123 Test St",
        city="Boston",
        state_code="MA",
        postal_code="02111",
    )
    with factory() as db:
        for account in ("scope1", "scope2"):
            db.add(
                a.Store(
                    source_account_ref=account,
                    platform_code_raw="10008",
                    store_id="S9",
                    synced_at=datetime.now(UTC),
                )
            )
        db.commit()
    gate = Barrier(2)

    def save(index):
        with factory() as db:
            reader = PendingReader(db, frozenset({"scope1"}), frozenset({"S9"}))
            gate.wait(timeout=10)
            return a.add(reader, body, "user", str(index)).address_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(set(pool.map(save, [1, 2]))) == 1
    with factory() as db:
        reader = PendingReader(db, frozenset({"scope1"}), frozenset({"S9"}))
        other = PendingReader(db, frozenset({"scope2"}), frozenset({"S9"}))
        assert a.candidates(other, "scope2", "S9").total == 0
        with pytest.raises(ApiError):
            a.add(other, body, "user", "cross")
        with pytest.raises(sa.exc.IntegrityError):
            a.add(reader, body.model_copy(update={"address_line1": "New St"}), None, "failed")
        assert a.candidates(reader, "scope1", "S9").total == 1


def test_refresh_requires_whole_ticket_before_returning_boxes(factory):
    from unittest.mock import Mock

    from app.modules.pmc_wfs.shipment_status import refresh_due, refresh_ticket

    gateway = FakeWalmart(create=[shipped()], reconcile=[None])
    account, order, _, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id, "execute")
    (ticket,) = _tickets(factory, op.id)
    for sid in ("OTHER", "SHIP001"):
        gateway.reconcile_answers.append(
            [{**shipped(sid)[0], "status": "CANCELLED" if sid == "OTHER" else "IN_TRANSIT"}]
        )
        with factory() as s:
            svc = _service(s, account, gateway, [])
            if sid == "OTHER":
                with pytest.raises(ApiError):
                    refresh_ticket(s, gateway, svc.operation(op.id), ticket.id, "7")
            else:
                assert not refresh_ticket(
                    s, gateway, svc.operation(op.id), ticket.id, "7"
                ).cancelled
                t = s.get(WfsCreationTicket, ticket.id)
                t.result = {**t.result, "cancel_pending": True}
                s.commit()
        assert _holds(factory, order.id) == 2
    gateway.reconcile_answers.append([{**shipped()[0], "status": "CANCELED"}])
    refresh_due(factory, gateway, account, Mock())
    assert _holds(factory, order.id) == 0
    with factory() as s:
        svc = _service(s, account, gateway, [])
        assert refresh_ticket(s, gateway, svc.operation(op.id), ticket.id, "7").released_boxes == 0
        assert any(r.pending for r in CreationRows(svc.reader).list(RowQuery()).items)


@pytest.mark.parametrize("allowed", [True, False])
def test_cancel_order_once_then_readback_only(factory, allowed):
    from unittest.mock import Mock

    from app.modules.pmc_wfs.shipment_cancel import CancelCommand, request_cancel
    from app.modules.pmc_wfs.shipment_status import refresh_due

    gateway = FakeWalmart(create=[shipped() + shipped("SHIP002")], reconcile=[None])
    gateway.cancel_order = Mock(side_effect=TimeoutError())
    account, order, _, op, _ = _confirm(factory, gateway)
    run_operation(factory, gateway, op.id, "execute")
    (ticket,) = _tickets(factory, op.id)
    body = CancelCommand(
        inbound_order_id=ticket.inbound_order_id,
        shipment_ids=["SHIP001"],
        reason="数量需修改",
        confirmed=True,
    )
    with factory() as s:
        svc = _service(s, account, gateway, [])
        with pytest.raises(ApiError):
            request_cancel(svc, op.id, ticket.id, body, "7")
        s.rollback()
        body.shipment_ids.append("SHIP002")
        for _ in range(2):
            assert request_cancel(svc, op.id, ticket.id, body, "7").state == "requested"
    active = [
        {**shipped()[0], "status": "AWAITING_DELIVERY"},
        {
            **shipped("SHIP002")[0],
            "status": "AWAITING_DELIVERY" if allowed else "RECEIVING_IN_PROGRESS",
        },
    ]
    partial = [{**active[0], "status": "CANCELLED"}, active[1]]
    gateway.reconcile_answers.extend([active, partial])
    refresh_due(factory, gateway, account, Mock())
    assert _holds(factory, order.id) == 2
    assert gateway.cancel_order.call_count == int(allowed)
    if allowed:
        gateway.reconcile_answers.append([{**r, "status": "CANCELLED"} for r in active])
        refresh_due(factory, gateway, account, Mock())
        gateway.cancel_order.assert_called_once()
        assert _holds(factory, order.id) == 0
        with factory() as s:
            with pytest.raises(ApiError):
                _service(s, account, gateway, []).label(op.id, "SHIP001")
