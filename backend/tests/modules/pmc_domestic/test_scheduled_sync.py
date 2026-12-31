"""Task-center (scheduled) domestic sync: every local warehouse, rolling window, auto publish."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.modules.integration_sync.handlers import lingxing_pmc_domestic_sync as module
from app.modules.integration_sync.handlers.lingxing_pmc_domestic_sync import (
    PMC_DOMESTIC_HANDLERS,
    default_statement_window,
    local_warehouse_ids,
)
from app.modules.pmc_domestic import inbound_auto_publish as auto
from app.modules.pmc_domestic.inbound_builder import InboundDataError

NOW = datetime(2026, 11, 4, 18, 0, tzinfo=UTC)


def _run(interface_key: str, trigger: str = "schedule", window: bool = False):
    return SimpleNamespace(
        id=uuid4(),
        config_id=uuid4(),
        provider="lingxing",
        interface_key=interface_key,
        source_account_ref="account",
        trigger_type=trigger,
        status="queued",
        window_start=datetime(2026, 10, 1, tzinfo=UTC) if window else None,
        window_end=datetime(2026, 10, 31, tzinfo=UTC) if window else None,
        work_items_total=0,
    )


def _interface(handler):
    return SimpleNamespace(handler_key=handler.spec.handler_key, outbound_enabled=True)


def _handler(interface_key: str, **kwargs):
    handler = PMC_DOMESTIC_HANDLERS[interface_key](MagicMock(), **kwargs)
    handler.repository = MagicMock()
    handler.repository.get_config.return_value = SimpleNamespace(
        is_enabled=True, schedule_enabled=True, page_size=None, max_pages=None
    )
    handler.repository.get_retention_policy.return_value = SimpleNamespace(id=uuid4())
    return handler


def test_default_statement_window_is_last_30_days_with_exclusive_end():
    assert default_statement_window(date(2026, 11, 4)) == (date(2026, 10, 6), date(2026, 11, 5))


@pytest.mark.parametrize("trigger", ["schedule", "manual", "retry"])
def test_preflight_admits_task_center_triggers_and_fills_window(monkeypatch, trigger):
    monkeypatch.setattr(module, "utc_now", lambda: NOW)  # 2026-11-05 02:00 Asia/Shanghai
    handler = _handler("domesticWarehouseStatement")
    run = _run("domesticWarehouseStatement", trigger)
    _, _, window = handler._preflight(run, _interface(handler))
    assert window == (date(2026, 10, 7), date(2026, 11, 6))
    assert run.window_start == datetime(2026, 10, 7, tzinfo=UTC)
    assert run.window_end == datetime(2026, 11, 6, tzinfo=UTC)


def test_preflight_keeps_an_explicit_window_and_admits_backfill():
    handler = _handler("domesticWarehouseStatement")
    for trigger in ("manual", "backfill"):
        run = _run("domesticWarehouseStatement", trigger, window=True)
        assert handler._preflight(run, _interface(handler))[2] == (
            date(2026, 10, 1),
            date(2026, 10, 31),
        )
    with pytest.raises(module.PmcDomesticSyncError, match="NOT_AUTHORIZED"):
        handler._preflight(_run("domesticWarehouseStatement", "unknown"), _interface(handler))


def test_backfill_window_keeps_the_90_day_cap():
    handler = _handler("domesticWarehouseStatement")
    run = _run("domesticWarehouseStatement", "backfill", window=True)
    run.window_start = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(module.PmcDomesticSyncError, match="WINDOW_INVALID"):
        handler._preflight(run, _interface(handler))


def test_backfill_statement_runs_never_pair_for_publication():
    session = MagicMock()
    session.scalars.return_value.first.return_value = None
    auto._latest_succeeded(session, "account", auto.STATEMENT_INTERFACE)
    statement_sql = str(session.scalars.call_args.args[0]).split("WHERE")[1]
    auto._latest_succeeded(session, "account", auto.BATCH_INTERFACE)
    batch_sql = str(session.scalars.call_args.args[0]).split("WHERE")[1]
    assert "trigger_type" in statement_sql
    assert "trigger_type" not in batch_sql


def test_preflight_rejects_a_disabled_config():
    handler = _handler("domesticBatchDetailList")
    handler.repository.get_config.return_value = SimpleNamespace(
        is_enabled=False, schedule_enabled=False, page_size=None, max_pages=None
    )
    with pytest.raises(module.PmcDomesticSyncError, match="CONFIG_DISABLED"):
        handler._preflight(_run("domesticBatchDetailList"), _interface(handler))


def test_local_warehouses_are_undeleted_type_1_rows_of_the_latest_list():
    session = MagicMock()
    run_id = uuid4()
    rows = [
        SimpleNamespace(
            source_warehouse_id="90001", warehouse_type="1", payload_json={"is_delete": 0}
        ),
        SimpleNamespace(source_warehouse_id="16168", warehouse_type="1", payload_json={}),
        SimpleNamespace(
            source_warehouse_id="90002", warehouse_type="1", payload_json={"is_delete": 1}
        ),
        SimpleNamespace(
            source_warehouse_id="900", warehouse_type="3", payload_json={"is_delete": 0}
        ),
    ]
    session.scalars.side_effect = [MagicMock(first=MagicMock(return_value=run_id)), rows]
    assert local_warehouse_ids(session, "account") == ("16168", "90001")


def test_local_warehouses_empty_without_a_successful_list():
    session = MagicMock()
    session.scalars.return_value.first.return_value = None
    assert local_warehouse_ids(session, "account") == ()


def _page_client():
    client = MagicMock()
    client.fetch_inbound_page.return_value = SimpleNamespace(
        response_json={"code": 0, "total": 0, "data": []},
        is_success=True,
        pulled_at=NOW,
        attempt_no=1,
    )
    return client


def _stub_pages(handler):
    handler._persist_raw_response = MagicMock()
    handler._publish_page = MagicMock(return_value=(0, 0))
    works = []

    def start(run, ordinal, offset, length, window):
        work = SimpleNamespace(
            id=uuid4(), ordinal=ordinal, wids=handler._warehouse_id, status="running"
        )
        works.append(work)
        return work

    handler._start_work_item = start
    return works


@pytest.mark.parametrize("interface_key", ["domesticBatchDetailList", "domesticWarehouseStatement"])
def test_execute_pulls_every_local_warehouse_then_auto_publishes(monkeypatch, interface_key):
    monkeypatch.setattr(module, "sleep", lambda _: None)
    monkeypatch.setattr(module, "utc_now", lambda: NOW)
    monkeypatch.setattr(module, "local_warehouse_ids", lambda session, account: ("16168", "90001"))
    published = []
    monkeypatch.setattr(
        module, "publish_latest_inbound", lambda *args: published.append(args) or []
    )
    client = _page_client()
    handler = _handler(interface_key, client=client)
    works = _stub_pages(handler)
    run = _run(interface_key)
    run.work_items_succeeded = run.work_items_failed = run.records_seen = run.records_written = 0

    result = handler.execute(run, _interface(handler))

    assert result.status == "succeeded"
    bodies = [c.kwargs["body"] for c in client.fetch_inbound_page.call_args_list]
    assert [b["wids"] for b in bodies] == ["16168", "90001"]
    if interface_key == "domesticBatchDetailList":
        assert all(b["show_zero_stock"] == 1 for b in bodies)
    assert [w.ordinal for w in works] == [1, 2]
    assert [w.wids for w in works] == ["16168", "90001"]
    assert len(published) == 1 and published[0][1:] == (run.id, "account", "Asia/Shanghai")


def test_execute_without_local_warehouses_fails_before_any_request(monkeypatch):
    monkeypatch.setattr(module, "local_warehouse_ids", lambda session, account: ())
    client = _page_client()
    handler = _handler("domesticBatchDetailList", client=client)
    run = _run("domesticBatchDetailList")
    run.work_items_failed = 0
    result = handler.execute(run, _interface(handler))
    assert result.status == "failed"
    assert run.error_code == "SYNC_DOMESTIC_LOCAL_WAREHOUSES_MISSING"
    assert not client.fetch_inbound_page.called


def test_one_warehouse_failing_fails_the_whole_run_and_skips_publish(monkeypatch):
    monkeypatch.setattr(module, "sleep", lambda _: None)
    monkeypatch.setattr(module, "utc_now", lambda: NOW)
    monkeypatch.setattr(module, "local_warehouse_ids", lambda session, account: ("16168", "90001"))
    published = []
    monkeypatch.setattr(module, "publish_latest_inbound", lambda *a: published.append(a))
    client = _page_client()
    ok = client.fetch_inbound_page.return_value
    client.fetch_inbound_page.side_effect = [ok, RuntimeError("network")]
    handler = _handler("domesticBatchDetailList", client=client)
    _stub_pages(handler)
    run = _run("domesticBatchDetailList")
    run.work_items_succeeded = run.work_items_failed = run.records_seen = run.records_written = 0

    result = handler.execute(run, _interface(handler))

    assert result.status == "failed" and run.error_code == "SYNC_DOMESTIC_TRANSPORT_FAILED"
    assert published == []


def test_one_time_script_scope_stays_single_warehouse_without_auto_publish(monkeypatch):
    monkeypatch.setattr(module, "sleep", lambda _: None)
    monkeypatch.setattr(module, "utc_now", lambda: NOW)
    monkeypatch.setattr(
        module, "local_warehouse_ids", lambda *a: pytest.fail("script scope must not resolve")
    )
    published = []
    monkeypatch.setattr(module, "publish_latest_inbound", lambda *a: published.append(a))
    client = _page_client()
    handler = _handler("domesticBatchDetailList", client=client, warehouse_id="16168")
    _stub_pages(handler)
    run = _run("domesticBatchDetailList", "manual")
    run.work_items_succeeded = run.work_items_failed = run.records_seen = run.records_written = 0

    assert handler.execute(run, _interface(handler)).status == "succeeded"
    assert [c.kwargs["body"]["wids"] for c in client.fetch_inbound_page.call_args_list] == ["16168"]
    assert published == []


# --- auto publish --------------------------------------------------------------------------


def _sync_run(interface_key: str, finished_at: datetime):
    return SimpleNamespace(id=uuid4(), interface_key=interface_key, finished_at=finished_at)


def _plan(monkeypatch, batch, statement, batch_wh, statement_wh):
    runs = {auto.BATCH_INTERFACE: batch, auto.STATEMENT_INTERFACE: statement}
    monkeypatch.setattr(auto, "_latest_succeeded", lambda s, a, key: runs[key])
    scopes = {batch.id: batch_wh, statement.id: statement_wh}
    monkeypatch.setattr(auto, "_scoped_warehouses", lambda s, run_id: scopes[run_id])


def test_plan_pairs_latest_runs_and_intersects_their_warehouses(monkeypatch):
    batch = _sync_run(auto.BATCH_INTERFACE, NOW)
    statement = _sync_run(auto.STATEMENT_INTERFACE, NOW - timedelta(minutes=5))
    _plan(monkeypatch, batch, statement, {"16168", "90001"}, {"16168", "90001", "1"})
    assert auto.plan_inbound_publication(MagicMock(), "account") == (
        batch,
        statement,
        ["16168", "90001"],
    )


def test_plan_waits_when_the_pair_is_not_from_the_same_run_day(monkeypatch):
    batch = _sync_run(auto.BATCH_INTERFACE, NOW)
    statement = _sync_run(auto.STATEMENT_INTERFACE, NOW - timedelta(hours=13))
    _plan(monkeypatch, batch, statement, {"16168"}, {"16168"})
    assert auto.plan_inbound_publication(MagicMock(), "account") is None


def test_scoped_warehouses_refuse_an_unscoped_run():
    session = MagicMock()
    session.scalars.return_value = [
        SimpleNamespace(request_safe_params={"wids": "16168"}),
        SimpleNamespace(request_safe_params={"offset": 0}),
    ]
    assert auto._scoped_warehouses(session, uuid4()) == set()
    session.scalars.return_value = [SimpleNamespace(request_safe_params={"wids": "16168"})]
    assert auto._scoped_warehouses(session, uuid4()) == {"16168"}


def _publish_setup(monkeypatch, fail_warehouse=None):
    batch = _sync_run(auto.BATCH_INTERFACE, NOW)
    statement = _sync_run(auto.STATEMENT_INTERFACE, NOW)
    monkeypatch.setattr(
        auto,
        "plan_inbound_publication",
        lambda s, a: (batch, statement, ["16168", "90001", "90003"]),
    )
    unchanged = SimpleNamespace(batch_run_id=batch.id, statement_run_ids=[str(statement.id)])
    session = MagicMock()
    session.scalars.side_effect = [
        MagicMock(first=MagicMock(return_value=unchanged)),
        MagicMock(first=MagicMock(return_value=None)),
        MagicMock(first=MagicMock(return_value=None)),
    ]
    identity = uuid4()
    calls = []

    class FakePublisher:
        def __init__(self, session):
            pass

        def publish(self, **kwargs):
            calls.append(kwargs)
            if kwargs["warehouse"] == fail_warehouse:
                raise InboundDataError("INBOUND_ZERO_STOCK_SNAPSHOT_REQUIRED")
            return identity

    monkeypatch.setattr(auto, "InboundPublisher", FakePublisher)
    events = []
    repository = MagicMock()
    repository.add_event.side_effect = events.append
    repository.next_event_sequence.return_value = 7
    monkeypatch.setattr(auto, "IntegrationSyncRepository", lambda s: repository)
    outcomes = auto.publish_latest_inbound(session, uuid4(), "account", "Asia/Shanghai")
    return session, outcomes, calls, events, identity, batch, statement


def test_publish_changed_warehouses_together_and_skip_unchanged(monkeypatch):
    session, outcomes, calls, events, identity, batch, statement = _publish_setup(monkeypatch)

    assert [(o.warehouse_id, o.status, o.code) for o in outcomes] == [
        ("16168", "unchanged", "INBOUND_AUTO_UNCHANGED"),
        ("90001", "published", "INBOUND_AUTO_PUBLISHED"),
        ("90003", "published", "INBOUND_AUTO_PUBLISHED"),
    ]
    assert [c["warehouse"] for c in calls] == ["90001", "90003"]
    assert all(c["commit"] is False for c in calls)
    assert calls[0]["batch_run_id"] == batch.id
    assert calls[0]["statement_run_ids"] == [statement.id]
    assert calls[0]["source_timezone"] == "Asia/Shanghai"
    assert [e.message_code for e in events] == [o.code for o in outcomes]
    assert events[1].safe_details["publication_id"] == str(identity)
    assert not session.rollback.called
    # One commit for all versions, one for the events.
    assert session.commit.call_count == 2


def test_one_warehouse_failing_rolls_back_every_warehouse(monkeypatch):
    session, outcomes, calls, events, _, _, _ = _publish_setup(monkeypatch, fail_warehouse="90003")

    assert [(o.warehouse_id, o.status, o.code) for o in outcomes] == [
        ("16168", "unchanged", "INBOUND_AUTO_UNCHANGED"),
        ("90001", "rolled_back", "INBOUND_AUTO_ROLLED_BACK"),
        ("90003", "failed", "INBOUND_ZERO_STOCK_SNAPSHOT_REQUIRED"),
    ]
    assert [c["warehouse"] for c in calls] == ["90001", "90003"]
    session.rollback.assert_called_once()
    assert all(e.safe_details["publication_id"] is None for e in events)
    # Only the events are committed; no board version is.
    session.commit.assert_called_once()


def test_first_warehouse_failing_stops_before_the_rest(monkeypatch):
    session, outcomes, calls, _, _, _, _ = _publish_setup(monkeypatch, fail_warehouse="90001")

    assert [c["warehouse"] for c in calls] == ["90001"]
    assert [(o.warehouse_id, o.status) for o in outcomes] == [
        ("16168", "unchanged"),
        ("90001", "failed"),
        ("90003", "rolled_back"),
    ]
    session.rollback.assert_called_once()


def test_publish_does_nothing_without_a_pair(monkeypatch):
    monkeypatch.setattr(auto, "plan_inbound_publication", lambda s, a: None)
    session = MagicMock()
    assert auto.publish_latest_inbound(session, uuid4(), "account", "Asia/Shanghai") == []
    assert not session.commit.called


@pytest.mark.parametrize("interface_key", sorted(module.PMC_DOMESTIC_HANDLERS))
def test_task_center_admits_every_trigger_for_domestic_interfaces(interface_key):
    from app.modules.integration_sync.models import IntegrationInterface
    from app.modules.integration_sync.pmc_domestic_catalog import (
        PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY,
    )
    from app.modules.integration_sync.repository import RECOVERABLE_INTERFACE_KEYS
    from app.modules.integration_sync.schemas import BackfillRequest, TriggerRequest
    from app.modules.integration_sync.service import IntegrationSyncService

    spec = PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY[interface_key]
    interface = IntegrationInterface(
        id=uuid4(),
        provider="lingxing",
        interface_key=interface_key,
        method="POST",
        endpoint_path=spec.endpoint_path,
        request_kind=spec.request_kind,
        handler_key=spec.handler_key,
        outbound_enabled=True,
    )
    config = SimpleNamespace(
        id=uuid4(),
        interface_id=interface.id,
        source_account_ref="account",
        is_enabled=True,
        schedule_enabled=True,
        max_pages=None,
    )
    service = IntegrationSyncService(MagicMock())
    service.repository = MagicMock()
    service.repository.get_config.return_value = config
    service.repository.get_interface.return_value = interface
    service.repository.find_run_by_idempotency.return_value = None
    service.repository.add_run.side_effect = lambda run: setattr(run, "id", uuid4()) or run
    common = {
        "actor_ref": "synthetic-user",
        "request_id": "synthetic-request",
        "account_refs": frozenset({"account"}),
    }
    manual = service.create_manual_run(config.id, TriggerRequest(reason="synthetic"), **common)
    backfill = service.create_backfill_run(
        config.id,
        BackfillRequest(
            reason="synthetic",
            window_start=datetime(2026, 9, 1, tzinfo=UTC),
            window_end=datetime(2026, 9, 30, tzinfo=UTC),
        ),
        **common,
    )
    assert manual.status.value == "queued"
    assert backfill.status.value == "queued"
    assert interface_key in RECOVERABLE_INTERFACE_KEYS


@pytest.mark.parametrize("interface_key", ["domesticBatchDetailList", "domesticWarehouseStatement"])
def test_each_warehouse_pages_under_its_own_scope_key(interface_key):
    """2026-12-14 生产：第二个仓库的第一页 offset 也是 0，不带仓库号会撞唯一键。

    uq_gov_sync_work_offset = (run_id, request_kind, scope_key, offset_value)。
    """
    handler = _handler(interface_key)
    run = _run(interface_key)
    window = (None, None)
    for warehouse in ("16168", "90001"):
        handler._warehouse_id = warehouse
        handler._start_work_item(run, 1, 0, 400, window)
        handler._start_work_item(run, 2, 400, 400, window)

    works = [c.args[0][0] for c in handler.repository.add_work_items.call_args_list]
    keys = [(w.run_id, w.request_kind, w.scope_key, w.offset_value) for w in works]
    assert len(set(keys)) == len(keys) == 4
    assert [w.scope_key for w in works] == ["16168", "16168", "90001", "90001"]
    assert all(w.request_safe_params["wids"] == w.scope_key for w in works)


def test_unscoped_interfaces_keep_the_empty_scope_key():
    handler = _handler("domesticInventoryDetails")
    run = _run("domesticInventoryDetails")
    handler._start_work_item(run, 1, 0, 200, (None, None))
    work = handler.repository.add_work_items.call_args.args[0][0]
    assert work.scope_key == ""
    assert "wids" not in work.request_safe_params


@pytest.mark.parametrize(
    "feed,trigger,expected",
    [
        ("domesticBatchStatementList", "schedule", True),
        ("domesticBatchDetailList", "manual", True),
        ("domesticWarehouseStatement", "retry", True),
        ("domesticBatchStatementList", "backfill", False),
        ("domesticInventoryDetails", "schedule", False),
    ],
)
def test_packing_release_only_after_current_domestic_feeds(monkeypatch, feed, trigger, expected):
    from app.modules.pmc_domestic import packing_release

    release = MagicMock()
    monkeypatch.setattr(packing_release, "after_sync", release)
    monkeypatch.setattr(module, "publish_latest_inbound", MagicMock())
    monkeypatch.setattr(module, "local_warehouse_ids", lambda *_: ("16168",))
    handler = _handler(feed, client=MagicMock())
    run = _run(feed, trigger, window=trigger == "backfill")
    handler._execute_pages = MagicMock(return_value=SimpleNamespace(status="succeeded"))
    handler.execute(run, _interface(handler))
    if expected:
        release.assert_called_once_with(handler.session, "account", run.id)
    else:
        release.assert_not_called()
    release.reset_mock()
    handler._execute_pages.return_value = SimpleNamespace(status="failed")
    handler.execute(run, _interface(handler))
    release.assert_not_called()
