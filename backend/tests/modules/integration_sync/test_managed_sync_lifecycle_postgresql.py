"""Committed multi-connection lifecycle checks; no external provider calls."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from celery import Celery
from celery.contrib.testing.worker import start_worker
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.modules.finance_cashflow.models import FinanceCashApproval
from app.modules.integration_sync import execution, tasks
from app.modules.integration_sync.execution import SyncRunExecutionService
from app.modules.integration_sync.execution_registry import DISPATCH_RESERVATION_SECONDS
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncLock,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    IntegrationSyncRunWorkItem,
)
from app.modules.integration_sync.product_info_runner import ProductInfoOneTimeRunError
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.scheduler import IntegrationSchedulerService
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic
from tests.modules.finance_cashflow.test_approvals_postgresql import (
    PAYMENT_CODE,
    SERIAL,
    TEST_CODES,
    FakeClient,
    detail,
    handler_module,
    make_run,
)


@pytest.fixture
def lifecycle_engine() -> Iterator[sa.Engine]:
    url = admin_url()
    database = create_database(url, "sync_lifecycle")
    engine = None
    try:
        upgraded = _alembic(url, database, "head")
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        drop_database(url, database)


def _seed_run(
    session: Session, *, provider: str = "lingxing", key: str = "purchaseOrderList"
) -> UUID:
    interface = session.scalar(
        sa.select(IntegrationInterface).where(
            IntegrationInterface.provider == provider,
            IntegrationInterface.interface_key == key,
        )
    )
    if interface is None:
        interface = IntegrationInterface(
            provider=provider,
            interface_key=key,
            display_name="Synthetic",
            method="POST",
            endpoint_path="/synthetic/" + uuid4().hex,
            request_kind="offset_page",
            handler_key="synthetic",
            contract_version="synthetic",
            outbound_enabled=True,
        )
        session.add(interface)
        session.flush()
    config = IntegrationSyncConfig(
        interface_id=interface.id,
        source_account_ref="synthetic-" + uuid4().hex,
        is_enabled=True,
        schedule_enabled=True,
        schedule_cron="0 * * * *",
        schedule_timezone="UTC",
        next_run_at=datetime.now(UTC) - timedelta(hours=1),
    )
    session.add(config)
    session.flush()
    run = IntegrationSyncRun(
        config_id=config.id,
        interface_id=interface.id,
        provider=provider,
        interface_key=key,
        source_account_ref=config.source_account_ref,
        trigger_type="manual",
        status="queued",
        idempotency_key=uuid4().hex,
        queued_at=datetime.now(UTC) - timedelta(hours=1),
    )
    session.add(run)
    session.commit()
    return run.id


def _running(session: Session, run_id: UUID, *, lease: bool, evidence: bool) -> None:
    run = session.get(IntegrationSyncRun, run_id)
    assert run is not None
    started = datetime.now(UTC) - timedelta(minutes=20)
    run.status = "running"
    run.started_at = started
    run.work_items_total = 1
    session.add(
        IntegrationSyncRunWorkItem(
            run_id=run_id,
            ordinal=1,
            request_kind="offset_page",
            status="running",
            attempt_count=1,
            request_safe_params={},
            offset_value=0,
            length_value=1,
            started_at=started,
        )
    )
    if evidence:
        session.add(
            IntegrationSyncRunEvent(
                run_id=run_id,
                sequence_no=1,
                event_type="state_transition",
                from_status="queued",
                to_status="running",
                message_code="SYNC_RUN_STARTED",
                actor_ref="worker",
                occurred_at=started,
            )
        )
    if lease:
        session.add(
            IntegrationSyncLock(
                provider=run.provider,
                interface_key=run.interface_key,
                run_id=run_id,
                lock_token_hash="a" * 64,
                acquired_at=started,
                heartbeat_at=started,
                expires_at=started + timedelta(minutes=5),
            )
        )
    session.commit()


def test_dispatch_reservation_serializes_and_expires(lifecycle_engine: sa.Engine) -> None:
    now = datetime.now(UTC)
    with Session(lifecycle_engine) as first, Session(lifecycle_engine) as second:
        run_id = _seed_run(first)
        original = IntegrationSyncRepository(first)
        other = IntegrationSyncRepository(second)
        assert original.reserve_dispatch(run_id, now) is not None
        assert other.reserve_dispatch(run_id, now) is None
        second.rollback()
        first.commit()
        assert other.reserve_dispatch(run_id, now) is None
        second.rollback()
        assert run_id not in other.list_recoverable_queued_run_ids(now, limit=100)
        second.rollback()
        future = now + timedelta(seconds=DISPATCH_RESERVATION_SECONDS + 1)
        assert other.reserve_dispatch(run_id, future) is not None
        second.rollback()


def test_due_config_waits_for_queued_and_running_runs(lifecycle_engine: sa.Engine) -> None:
    now = datetime.now(UTC)
    with Session(lifecycle_engine) as session:
        run_id = _seed_run(session)
        run = session.get(IntegrationSyncRun, run_id)
        assert run is not None and run.config_id is not None
        config_id = run.config_id
        repository = IntegrationSyncRepository(session)
        assert config_id not in {c.id for c in repository.list_due_configs(now, limit=100)}
        run.status = "running"
        run.started_at = now
        session.commit()
        assert config_id not in {c.id for c in repository.list_due_configs(now, limit=100)}
        run.status = "succeeded"
        run.finished_at = now
        session.commit()
        assert config_id in {c.id for c in repository.list_due_configs(now, limit=100)}


def test_busy_run_is_not_recovered_until_transaction_releases(
    lifecycle_engine: sa.Engine,
) -> None:
    with Session(lifecycle_engine) as first, Session(lifecycle_engine) as second:
        run_id = _seed_run(first)
        _running(first, run_id, lease=True, evidence=True)
        assert IntegrationSyncRepository(first).get_run_for_update(run_id) is not None
        second.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
        assert run_id not in IntegrationSchedulerService(second).recover_expired_runs()
        busy = first.get(IntegrationSyncRun, run_id)
        assert busy is not None and busy.status == "running"
        first.rollback()
        assert run_id in IntegrationSchedulerService(second).recover_expired_runs()
        first.expire_all()
        saved = first.get(IntegrationSyncRun, run_id)
        assert saved is not None and saved.status == "failed"
        assert saved.work_items_failed == 1
        assert saved.error_code == "SYNC_LOCK_LEASE_EXPIRED"
        assert IntegrationSyncRepository(first).get_lock_for_run(run_id) is None
        with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
            SyncRunExecutionService(first)._guard_managed_commit(run_id)


def test_only_managed_unleased_orphans_are_recovered(lifecycle_engine: sa.Engine) -> None:
    with Session(lifecycle_engine) as session:
        managed = _seed_run(session, key="purchaseOrderList")
        _running(session, managed, lease=False, evidence=True)
        legacy = _seed_run(session, key="domesticBatchDetailList")
        _running(session, legacy, lease=False, evidence=False)
        recovered = IntegrationSchedulerService(session).recover_expired_runs()
        assert managed in recovered and legacy not in recovered
        session.expire_all()
        old = session.get(IntegrationSyncRun, legacy)
        fixed = session.get(IntegrationSyncRun, managed)
        assert old is not None and old.status == "running"
        assert fixed is not None and fixed.error_code == "SYNC_LOCK_LEASE_MISSING"


def test_feishu_real_handler_with_independent_committed_heartbeat(
    lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = sessionmaker(lifecycle_engine)
    monkeypatch.setenv("FINANCE_APPROVAL_CODES", TEST_CODES)
    monkeypatch.setattr(execution, "get_session_factory", lambda: factory)
    client = FakeClient({"inst1": (PAYMENT_CODE, detail())})
    monkeypatch.setattr(handler_module, "client_factory", lambda: client)
    get_settings.cache_clear()
    try:
        with factory() as session:
            run = make_run(session)
            session.commit()
            run_id = run.id
            SyncRunExecutionService(session).execute(run_id)
        with factory() as observer:
            saved = observer.get(IntegrationSyncRun, run_id)
            assert saved is not None and saved.status == "succeeded", (
                saved.error_code if saved is not None else None
            )
            assert saved.finished_at is not None
            assert IntegrationSyncRepository(observer).get_lock_for_run(run_id) is None
            assert observer.scalars(sa.select(FinanceCashApproval)).one().serial_number == SERIAL
    finally:
        get_settings.cache_clear()


def test_dedicated_queue_serializes_distinct_runs_and_recovers_reservation(
    lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    with Session(lifecycle_engine) as first, Session(lifecycle_engine) as second:
        oldest_id = _seed_run(first)
        newest_id = _seed_run(first, key="productList")
        now = datetime.now(UTC)
        oldest = first.get(IntegrationSyncRun, oldest_id)
        assert oldest is not None
        oldest.queued_at = now - timedelta(days=2)
        first.commit()
        original = IntegrationSyncRepository(first)
        other = IntegrationSyncRepository(second)
        assert other.reserve_dispatch(newest_id, now) is None
        second.rollback()
        assert original.reserve_dispatch(oldest_id, now) is not None
        assert other.reserve_dispatch(newest_id, now) is None
        second.rollback()
        first.commit()
        assert other.reserve_dispatch(oldest_id, now) is None
        assert other.reserve_dispatch(newest_id, now) is None
        second.rollback()
        future = now + timedelta(seconds=DISPATCH_RESERVATION_SECONDS + 1)
        assert other.reserve_dispatch(oldest_id, future) is not None
        second.commit()
        oldest = first.get(IntegrationSyncRun, oldest_id)
        assert oldest is not None
        oldest.status = "running"
        oldest.started_at = future
        first.commit()
        assert other.reserve_dispatch(newest_id, future) is None
        second.rollback()
        oldest.status = "succeeded"
        oldest.finished_at = future
        first.commit()
        assert other.reserve_dispatch(newest_id, future) is not None
        second.commit()


def test_expired_redis_message_is_discarded_and_durable_run_can_be_republished(
    lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The lifecycle fixture already enforces the dedicated local CI database.
    # Use the same isolated Redis service as the packing acceptance tests,
    # with a unique queue and prefix; never flush the shared Redis database.
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    factory = sessionmaker(lifecycle_engine)
    with factory() as session:
        run_id = _seed_run(session)
    now = datetime.now(UTC)
    queue = "sync-expiry-" + uuid4().hex
    received: list[str] = []
    barrier = Event()
    completed = Event()
    with Celery(
        "sync_expiry_ci", broker="redis://127.0.0.1:6379/15", set_as_current=False
    ) as broker_app:
        broker_app.conf.update(
            task_default_queue=queue,
            task_default_routing_key=queue,
            task_ignore_result=True,
            worker_prefetch_multiplier=1,
            broker_transport_options={"global_keyprefix": queue + ":"},
        )

        @broker_app.task(name=queue + ".probe", shared=False)
        def probe(value: str) -> None:
            received.append(value)
            if value == "barrier":
                barrier.set()
            else:
                completed.set()

        monkeypatch.setattr(tasks, "get_session_factory", lambda: factory)
        monkeypatch.setattr(tasks, "integration_sync_execution_queue", lambda: queue)
        monkeypatch.setattr(tasks, "execute_sync_run", probe)
        monkeypatch.setattr(tasks, "utc_now", lambda: now)
        # Shorten only the outgoing Celery expiry; the PostgreSQL reservation
        # retains its production TTL. Advance the test clock rather than wait
        # ten minutes. A real Redis worker must discard the expired message.
        monkeypatch.setattr(tasks, "DISPATCH_RESERVATION_SECONDS", -1)
        try:
            tasks.dispatch_sync_run(run_id)
            probe.apply_async(args=("barrier",), queue=queue)
            with start_worker(broker_app, perform_ping_check=False, pool="solo", queues=[queue]):
                assert barrier.wait(15), "Redis worker did not consume the barrier"
                assert received == ["barrier"]
                with factory() as session:
                    run = session.get(IntegrationSyncRun, run_id)
                    assert run is not None and run.status == "queued"
                    repo = IntegrationSyncRepository(session)
                    assert repo.reserve_dispatch(run_id, now) is None
                future = now + timedelta(seconds=DISPATCH_RESERVATION_SECONDS + 1)
                monkeypatch.setattr(tasks, "utc_now", lambda: future)
                monkeypatch.setattr(
                    tasks, "DISPATCH_RESERVATION_SECONDS", DISPATCH_RESERVATION_SECONDS
                )
                tasks.dispatch_sync_run(run_id)
                assert completed.wait(15), "Redis worker did not consume the recovered message"
                assert received == ["barrier", str(run_id)]
                with factory() as session:
                    events = session.scalars(
                        sa.select(IntegrationSyncRunEvent).where(
                            IntegrationSyncRunEvent.run_id == run_id,
                            IntegrationSyncRunEvent.event_type == "dispatch_reserved",
                        )
                    ).all()
                    assert len(events) == 2
        finally:
            with broker_app.connection_for_write() as connection:
                connection.default_channel.queue_delete(queue)


def test_publish_failure_preserves_durable_run_for_recovery(
    lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    factory = sessionmaker(lifecycle_engine)
    with factory() as session:
        run_id = _seed_run(session)
    now = datetime.now(UTC)
    monkeypatch.setattr(tasks, "get_session_factory", lambda: factory)
    monkeypatch.setattr(tasks, "utc_now", lambda: now)

    def unavailable(*args, **kwargs):
        raise ConnectionError("synthetic broker outage")

    monkeypatch.setattr(tasks.execute_sync_run, "apply_async", unavailable)
    with pytest.raises(tasks.TaskDispatchError, match="task dispatch is unavailable"):
        tasks.dispatch_sync_run(run_id)
    with factory() as session:
        run = session.get(IntegrationSyncRun, run_id)
        assert run is not None and run.status == "queued"
        repo = IntegrationSyncRepository(session)
        assert repo.reserve_dispatch(run_id, now) is None
        future = now + timedelta(seconds=DISPATCH_RESERVATION_SECONDS + 1)
        session.rollback()
        assert repo.reserve_dispatch(run_id, future) is not None


def test_parallel_capacity_and_group_recovery(
    lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    monkeypatch.setenv("INTEGRATION_SYNC_DISPATCH_CAPACITY", "3")
    with Session(lifecycle_engine) as first, Session(lifecycle_engine) as other:
        sp, sv, shipping, detail_id, plan, order, fx = [
            _seed_run(first, key=key)
            for key in (
                "walmartAdItemSpList",
                "walmartAdItemSvList",
                "finShippingList",
                "finShippingDetail",
                "purchasePlanList",
                "purchaseOrderList",
                "lingxingFxRate",
            )
        ]
        a = IntegrationSyncRepository(first)
        b = IntegrationSyncRepository(other)
        now = datetime.now(UTC)
        assert b.reserve_dispatch(fx, now) is None
        other.rollback()
        assert [r.id for r in a.reserve_scheduled_batch(now)] == [sp, shipping, plan]
        assert b.reserve_scheduled_batch(now) == []
        first.commit()
        other.rollback()
        assert b.dispatch_candidates(now) == []
        assert b.claim_has_reservation(sp)
        assert not b.claim_has_reservation(sv)
        other.rollback()
        _running(first, sp, lease=False, evidence=False)
        assert b.reserve_dispatch(fx, now) is None
        other.rollback()
        first.execute(
            sa.update(IntegrationSyncRun)
            .where(IntegrationSyncRun.id == shipping)
            .values(status="succeeded", started_at=now, finished_at=now)
        )
        first.commit()
        # A running task and two distinct reservations occupy three slots.
        assert b.dispatch_candidates(now) == [detail_id]
        assert b.reserve_dispatch(detail_id, now) is not None
        other.commit()
        assert a.dispatch_candidates(now) == []
        monkeypatch.setenv("INTEGRATION_SYNC_DISPATCH_CAPACITY", "1")
        assert a.dispatch_candidates(now) == []
        monkeypatch.setenv("INTEGRATION_SYNC_DISPATCH_CAPACITY", "3")
        future = now + timedelta(seconds=DISPATCH_RESERVATION_SECONDS + 2)
        assert a.dispatch_candidates(future) == [detail_id, plan]
        monkeypatch.setattr("app.modules.integration_sync.repository.utc_now", lambda: future)
        assert not a.claim_has_reservation(detail_id)
        first.rollback()
        # A purchase handler commits its status before releasing the lease
        # after board publication. No other purchase may overtake that step.
        _running(first, plan, lease=True, evidence=False)
        first.execute(
            sa.update(IntegrationSyncRun)
            .where(IntegrationSyncRun.id == plan)
            .values(status="succeeded", finished_at=now)
        )
        first.commit()
        assert b.dispatch_candidates(future) == [detail_id]
        lease = a.get_lock_for_run(plan)
        assert lease is not None
        a.delete_lock(lease)
        first.commit()
        assert b.dispatch_candidates(future) == [detail_id, order]


def test_parallel_tick_publishes_three_committed_reservations(
    lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    monkeypatch.setenv("INTEGRATION_SYNC_DISPATCH_CAPACITY", "3")
    factory = sessionmaker(lifecycle_engine)
    with factory() as db:
        ids = [
            _seed_run(db, key=key)
            for key in (
                "productList",
                "batchGetProductInfo",
                "lingxingFxRate",
                "finShippingDetail",
                "wfsProfitOrder",
            )
        ]
    monkeypatch.setattr(tasks, "get_session_factory", lambda: factory)
    monkeypatch.setattr(IntegrationSchedulerService, "create_due_runs", lambda self: [])
    monkeypatch.setattr(IntegrationSchedulerService, "recover_expired_runs", lambda self: [])
    published = []

    def publish(**kwargs):
        with factory() as observer:
            assert (
                observer.scalar(
                    sa.select(sa.func.count())
                    .select_from(IntegrationSyncRunEvent)
                    .where(IntegrationSyncRunEvent.event_type == "dispatch_reserved")
                )
                == 3
            )
        assert kwargs["queue"] == "integration-sync"
        published.append(UUID(kwargs["args"][0]))
        if len(published) == 1:
            raise ConnectionError("synthetic")

    monkeypatch.setattr(tasks.execute_sync_run, "apply_async", publish)
    tasks.scheduler_tick.run()
    tasks.scheduler_tick.run()
    assert published == [ids[0], ids[2], ids[3]]


def test_parallel_delayed_message_and_product_child_use_reservations(
    lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    monkeypatch.setenv("INTEGRATION_SYNC_DISPATCH_CAPACITY", "3")
    with Session(lifecycle_engine) as db:
        parent = _seed_run(db, key="productList")
        seed = _seed_run(db, key="batchGetProductInfo")
        run = db.get(IntegrationSyncRun, parent)
        prior = db.get(IntegrationSyncRun, seed)
        assert run is not None and prior is not None
        config = db.get(IntegrationSyncConfig, prior.config_id)
        assert config is not None
        config.source_account_ref = run.source_account_ref
        prior.status = "succeeded"
        prior.started_at = prior.finished_at = datetime.now(UTC)
        db.commit()
        service = SyncRunExecutionService(db)
        repo = service.repository
        called = []

        def complete_parent(self, current, interface):
            called.append(current.id)
            current.status = "succeeded"
            current.finished_at = datetime.now(UTC)
            db.commit()
            return current

        monkeypatch.setattr(execution.LingxingProductListSyncHandler, "execute", complete_parent)
        expired = datetime.now(UTC) - timedelta(seconds=DISPATCH_RESERVATION_SECONDS + 10)
        assert repo.reserve_dispatch(parent, expired) is not None
        db.commit()
        service.execute(parent)
        assert not called
        assert repo.reserve_dispatch(parent, datetime.now(UTC)) is not None
        db.commit()
        service.execute(parent)
        service.execute(parent)
        assert called == [parent]
        child = db.scalars(
            sa.select(IntegrationSyncRun).where(IntegrationSyncRun.parent_run_id == parent)
        ).one()
        assert child.status == "queued" and child.config_id == config.id
        assert repo.dispatch_candidates(datetime.now(UTC)) == [child.id]


def test_split_slots(lifecycle_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "1")
    monkeypatch.setenv("INTEGRATION_SYNC_DISPATCH_CAPACITY", "3")
    monkeypatch.setenv("INTEGRATION_SYNC_SPLIT_ENABLED", "1")
    with Session(lifecycle_engine) as session:
        a = _seed_run(session)
        _seed_run(session, key="lingxingFxRate")
        b = _seed_run(session, provider="walmart", key="walmartAdsBilling")
        c = _seed_run(session, provider="internal", key="baseDataOperatingLinkage")
        _seed_run(session, provider="shopify", key="shopifyProducts")
        repo = IntegrationSyncRepository(session)
        now = datetime.now(UTC)
        assert set(repo.dispatch_candidates(now)) == {a, b, c}
        assert repo.reserve_dispatch(b, now) is not None
        session.commit()
        assert {r.id for r in repo.reserve_scheduled_batch(now)} == {a, c}
        session.commit()
        assert not repo.dispatch_candidates(now)
