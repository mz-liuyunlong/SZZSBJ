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
from app.modules.pmc_wfs.gateway import ROUTE_OFF_CODE, ROUTE_OFF_REASON, DisabledGateway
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


def _confirm(factory, gateway, boxes=(2,), dispatch=None, register=False):
    """Seed one packing order (2 boxes, 4 + 6 pcs), preview and confirm; returns ids.

    ``register`` registers the task-center task for the account first, schedule on, and
    confirms through the real readiness check; ``dispatch`` replaces the recording dispatcher
    (e.g. the real one)."""
    dispatched: list[str] = []
    with factory() as s:
        account, order, box, _lines = seed(s)
        check = None
        if register:
            _register(s, account)
            check = creation_task.require_task_ready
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


@pytest.mark.parametrize(
    ("gateway", "code", "words"),
    [
        (DisabledGateway(), "WFS_CREATION_DISABLED", "WFS 建单通道未启用"),
        # #420 审核 P1: the run carries the gateway's own code, same as 确认创建
        (
            DisabledGateway(ROUTE_OFF_REASON, code=ROUTE_OFF_CODE),
            ROUTE_OFF_CODE,
            "子服务器线路",
        ),
    ],
)
def test_task_run_with_the_switch_off_fails_with_the_reason(factory, gateway, code, words):
    _account, order, _box, op, _ = _confirm(factory, FakeWalmart())
    assert _holds(factory, order.id) == 2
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
        handler = creation_task.WfsCreationResultPollHandler(s, gateway=gateway, factory=factory)
        s.commit = lambda: None  # the fake run is not a database row
        handler.execute(run, interface)
    assert run.status == "failed" and run.error_code == code
    assert words in run.error_message
    # #424 终审：停止建货件时，还没发出的票判失败、箱子放回，不一直占着
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "FAILED" and ticket.error_code == code
    assert "箱子已放回" in ticket.result["error_message"]
    assert _holds(factory, order.id) == 0


def test_route_not_ready_after_confirm_fails_unsent_tickets_and_frees_boxes(factory):
    """#424 终审 2：确认之后子服务器线路出问题（Token / SSH / 脚本），worker 不发请求，
    票判失败、箱子放回；修好后可以点重试。"""

    class BrokenRoute(FakeWalmart):
        broken = False

        def validate(self, snapshot):
            self.calls.append(("validate",))
            if self.broken:
                raise ApiError(
                    code="WFS_STORE_SERVER_SSH_FAILED",
                    status_code=503,
                    message="店铺 HK9901 的子服务器线路没准备好：主服务器连不上店铺子服务器"
                    "（WFS_STORE_SERVER_SSH_FAILED）；未创建货件，也未占用箱子",
                )

    gateway = BrokenRoute(create=[shipped()])
    _account, order, _box, op, _ = _confirm(factory, gateway)
    assert _holds(factory, order.id) == 2
    gateway.broken = True
    gateway.calls.clear()
    with pytest.raises(ApiError):
        run_operation(factory, gateway, op.id, "execute")
    assert gateway.kinds() == ["validate"]  # no read-back, no create
    (ticket,) = _tickets(factory, op.id)
    assert ticket.state == "FAILED" and ticket.error_code == "WFS_STORE_SERVER_SSH_FAILED"
    assert "箱子已放回" in ticket.result["error_message"]
    assert "未占用箱子" not in ticket.result["error_message"]
    assert _holds(factory, order.id) == 0
    with factory() as s:
        assert s.get(WfsCreation, op.id).state == "FAILED"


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


def test_page_shows_creation_off_until_the_task_is_ready(factory):
    from app.modules.pmc_wfs.pending_router import creation_gateway

    gateway = FakeWalmart()
    with factory() as s:
        account, _order, _box, _lines = seed(s)
        s.commit()
        shown = creation_gateway(s, frozenset({account}), gateway)
        assert not shown.enabled and "还没登记" in shown.reason
        _register(s, account, schedule=False)
        shown = creation_gateway(s, frozenset({account}), gateway)
        assert not shown.enabled and "定时没打开" in shown.reason
        with pytest.raises(ApiError) as caught:  # same code as the service check (P3-2)
            shown.validate({})
        assert caught.value.code == "WFS_CREATION_TASK_NOT_READY"
        _register(s, account, schedule=True)
        assert creation_gateway(s, frozenset({account}), gateway) is gateway
        # Schedule on but unparsable: it would never fire, so not ready (P3-3).
        _interface, config = creation_task.interface_and_config(s, account)
        config.schedule_cron = "not a cron"
        s.commit()
        assert "写得不对" in (creation_task.task_not_ready(s, account) or "")
        assert not creation_gateway(s, frozenset({account}), gateway).enabled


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
