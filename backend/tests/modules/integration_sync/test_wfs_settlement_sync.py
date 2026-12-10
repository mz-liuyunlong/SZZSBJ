from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.lingxing.client import LingxingRawEnvelope
from app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync import (
    LingxingWfsSettlementSyncHandler,
)
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    RawRetentionPolicy,
)
from app.modules.warehouse_wfs.models import WfsSettlementCollection
from app.modules.warehouse_wfs.settlement_repository import (
    V2_ORDER_REVIEW_CODE,
    WfsSettlementRepository,
)
from app.modules.warehouse_wfs.store_discovery import WfsSettlementStore

SYNTHETIC_DATABASE_URL = "postgresql+psycopg://synthetic@db.invalid/synthetic"
NOW = datetime(2026, 10, 18, tzinfo=UTC)


@pytest.fixture(autouse=True)
def verified_collection_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    def finalize(
        _repository: object,
        collection: WfsSettlementCollection,
        **kwargs: Any,
    ) -> None:
        collection.collection_status = "verified"
        collection.verified_count = kwargs["accepted_count"]

    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync."
        "WfsSettlementRepository.finalize_collection",
        finalize,
    )


class FakeClient:
    def __init__(self, envelopes: list[LingxingRawEnvelope]) -> None:
        self.envelopes = envelopes
        self.calls: list[tuple[str, int, int]] = []

    def fetch_wfs_settlement_page(self, **kwargs: object) -> LingxingRawEnvelope:
        self.calls.append(
            (
                str(kwargs["store_id"]),
                int(str(kwargs["offset"])),
                int(str(kwargs["length"])),
            )
        )
        return self.envelopes.pop(0)


class ExplodingClient:
    def __init__(self) -> None:
        self.calls = 0

    def fetch_wfs_settlement_page(self, **_kwargs: object) -> LingxingRawEnvelope:
        self.calls += 1
        raise RuntimeError("unsafe provider detail must not escape")


def settings() -> Settings:
    return Settings.model_validate(
        {
            "APP_ENV": "test",
            "TEST_DATABASE_URL": SYNTHETIC_DATABASE_URL,
            "WFS_AUTO_DETECT_ENABLED": True,
            "WFS_AUTO_CASE_CREATE_ENABLED": False,
        }
    )


def envelope(
    store: str,
    page: int,
    rows: list[dict[str, JsonValue]],
    total: int,
) -> LingxingRawEnvelope:
    payload = cast(JsonValue, {"code": 0, "data": {"list": rows, "total": total}})
    return LingxingRawEnvelope(
        api_path="/basicOpen/multiplatform/profit/report/order",
        request_body_json={"offset": (page - 1) * 2, "length": 2, "sids": store},
        response_json=payload,
        response_code=200,
        is_success=True,
        pulled_at=NOW,
        page_no=page,
        page_size=2,
        store_id=store,
        object_type="wfs_settlement_profit_order",
        trace_id="trace-fixture",
        run_id="run-fixture",
        batch_id="work-fixture",
        attempt_no=1,
    )


def row(store_name: str, index: int) -> dict[str, JsonValue]:
    store_id = "1" if store_name == "A" else "2"
    return {
        "storeName": store_name,
        "storeId": store_id,
        "msku": "SKU-A",
        "settlementDate": "2026-10-10",
        "uniqueId": f"source-{store_name}-{index}",
        "rowIndex": index,
        "platformOrderNo": f"order-{store_name}-{index}",
        "salesNum": 1,
        "platformLogisticsAmount": "0",
        "wfsShipmentFee": "-6.95",
        "currencyCode": "USD",
        "platformCode": "10008",
        "transactionTypeS": 0,
    }


def dated_row(store_name: str, index: int, settlement_date: str) -> dict[str, JsonValue]:
    value = row(store_name, index)
    value["settlementDate"] = settlement_date
    return value


def run() -> IntegrationSyncRun:
    return IntegrationSyncRun(
        id=uuid4(),
        config_id=uuid4(),
        interface_id=uuid4(),
        provider="lingxing",
        interface_key="wfsProfitOrder",
        source_account_ref="primary",
        trigger_type="manual",
        status="running",
        idempotency_key="wfs-fixture",
        window_start=date(2026, 8, 19),
        window_end=date(2026, 10, 17),
        work_items_total=0,
        work_items_succeeded=0,
        work_items_failed=0,
        records_seen=0,
        records_written=0,
    )


def interface(run: IntegrationSyncRun) -> IntegrationInterface:
    return IntegrationInterface(
        id=run.interface_id,
        provider="lingxing",
        interface_key="wfsProfitOrder",
        display_name="WFS",
        method="POST",
        endpoint_path="/basicOpen/multiplatform/profit/report/order",
        request_kind="offset_page",
        handler_key="lingxing.wfs.profit_order.v1",
        contract_version="v1",
        outbound_enabled=True,
    )


def configured_handler(
    client: FakeClient,
    *,
    heartbeat: MagicMock | None = None,
) -> tuple[LingxingWfsSettlementSyncHandler, MagicMock]:
    session = MagicMock(spec=Session)
    handler = LingxingWfsSettlementSyncHandler(
        session,
        client=client,
        settings=settings(),
        heartbeat=heartbeat,
    )
    handler.repository = MagicMock()
    handler.repository.get_config.return_value = IntegrationSyncConfig(
        id=uuid4(),
        interface_id=uuid4(),
        source_account_ref="primary",
        is_enabled=True,
        schedule_enabled=False,
        page_size=2,
        max_pages=10,
        max_attempts=2,
    )
    handler.repository.get_retention_policy.return_value = RawRetentionPolicy(
        id=uuid4(),
        policy_key="lingxing-wfs-profit-order-v1",
        provider="lingxing",
        interface_key="wfsProfitOrder",
        hot_retention_days=365,
        archive_required=False,
        legal_hold=False,
        is_active=True,
    )
    handler.repository.add_raw_blob.side_effect = lambda value: value
    handler.repository.add_raw_request_ref.side_effect = lambda value: value
    return handler, session


def test_multi_store_full_pagination_and_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient(
        [
            envelope("1", 1, [row("A", 1), row("A", 2)], 3),
            envelope("1", 2, [row("A", 3)], 3),
            envelope("2", 1, [row("B", 1), row("B", 2)], 3),
            envelope("2", 2, [row("B", 3)], 3),
        ]
    )
    heartbeat = MagicMock()
    handler, session = configured_handler(client, heartbeat=heartbeat)
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.discover_walmart_stores",
        lambda *_args, **_kwargs: (
            WfsSettlementStore("primary", "1", "A", "1"),
            WfsSettlementStore("primary", "2", "B", "2"),
        ),
    )
    upsert = MagicMock(return_value=2)
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.WfsSettlementRepository.upsert_rows",
        upsert,
    )
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.detect_store_from_persisted_evidence",
        lambda *_args, **_kwargs: SimpleNamespace(would_create=1),
    )
    selected_run = run()

    result = handler.execute(selected_run, interface(selected_run))

    assert result.status == "completed"
    assert result.stores_completed == 2
    assert result.stores_failed == 0
    assert client.calls == [("1", 0, 2), ("1", 2, 2), ("2", 0, 2), ("2", 2, 2)]
    assert upsert.call_count == 4
    assert heartbeat.call_count == 8
    assert session.commit.call_count > 0


def test_duplicate_line_across_pages_fails_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duplicate = row("A", 1)
    client = FakeClient(
        [
            envelope("1", 1, [duplicate, row("A", 2)], 3),
            envelope("1", 2, [duplicate], 3),
        ]
    )
    handler, _ = configured_handler(client)
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.discover_walmart_stores",
        lambda *_args, **_kwargs: (WfsSettlementStore("primary", "1", "A", "1"),),
    )
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.WfsSettlementRepository.upsert_rows",
        lambda *_args, **_kwargs: 2,
    )
    detect = MagicMock()
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.detect_store_from_persisted_evidence",
        detect,
    )
    selected_run = run()

    result = handler.execute(selected_run, interface(selected_run))

    assert result.status == "failed"
    assert result.stores_failed == 1
    detect.assert_not_called()


def test_partial_store_failure_marks_run_failed_and_never_detects_failed_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient(
        [
            envelope("1", 1, [row("A", 1)], 1),
            envelope("2", 1, [], 1),
        ]
    )
    handler, _ = configured_handler(client)
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.discover_walmart_stores",
        lambda *_args, **_kwargs: (
            WfsSettlementStore("primary", "1", "A", "1"),
            WfsSettlementStore("primary", "2", "B", "2"),
        ),
    )
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.WfsSettlementRepository.upsert_rows",
        lambda *_args, **_kwargs: 1,
    )
    detect = MagicMock(return_value=SimpleNamespace(would_create=0))
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.detect_store_from_persisted_evidence",
        detect,
    )
    selected_run = run()

    result = handler.execute(selected_run, interface(selected_run))

    assert result.status == "completed_with_warnings"
    assert result.stores_completed == 1
    assert result.stores_failed == 1
    assert selected_run.status == "failed"
    assert selected_run.error_code == "SYNC_WFS_STORE_PARTIAL"
    assert detect.call_count == 1
    assert detect.call_args.kwargs["store_id"] == "1"
    assert detect.call_args.kwargs["collection_id"] is not None


def test_large_window_is_split_and_all_child_pages_are_collected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient(
        [
            envelope("1", 1, [row("A", 1), row("A", 2)], 5),
            envelope(
                "1",
                1,
                [dated_row("A", 1, "2026-10-10"), dated_row("A", 2, "2026-10-10")],
                2,
            ),
            envelope(
                "1",
                1,
                [dated_row("A", 3, "2026-10-11"), dated_row("A", 4, "2026-10-11")],
                3,
            ),
            envelope("1", 2, [dated_row("A", 5, "2026-10-11")], 3),
        ]
    )
    handler, _ = configured_handler(client)
    handler.repository.get_config.return_value.max_pages = 2
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.discover_walmart_stores",
        lambda *_args, **_kwargs: (WfsSettlementStore("primary", "1", "A", "1"),),
    )
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.WfsSettlementRepository.upsert_rows",
        lambda _repository, rows, **_kwargs: len(rows),
    )
    detect = MagicMock(return_value=SimpleNamespace(would_create=0))
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.detect_store_from_persisted_evidence",
        detect,
    )

    selected_run = run()
    selected_run.window_start = date(2026, 10, 10)
    selected_run.window_end = date(2026, 10, 11)
    result = handler.execute(selected_run, interface(selected_run))

    assert result.status == "completed"
    assert result.records_captured == 5
    assert [call[1:] for call in client.calls] == [(0, 2), (0, 2), (0, 2), (2, 2)]
    detect.assert_called_once()


def test_one_day_over_page_limit_fails_closed_before_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeClient([envelope("1", 1, [row("A", 1), row("A", 2)], 5)])
    handler, _ = configured_handler(client)
    handler.repository.get_config.return_value.max_pages = 2
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.discover_walmart_stores",
        lambda *_args, **_kwargs: (WfsSettlementStore("primary", "1", "A", "1"),),
    )
    detect = MagicMock()
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.detect_store_from_persisted_evidence",
        detect,
    )
    selected_run = run()
    selected_run.window_start = date(2026, 10, 17)
    selected_run.window_end = date(2026, 10, 17)

    result = handler.execute(selected_run, interface(selected_run))

    assert result.status == "failed"
    detect.assert_not_called()


def test_transport_exception_is_safely_terminalized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = ExplodingClient()
    handler, _ = configured_handler(cast(Any, client))
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.discover_walmart_stores",
        lambda *_args, **_kwargs: (WfsSettlementStore("primary", "1", "A", "1"),),
    )
    terminalize = MagicMock()
    monkeypatch.setattr(handler, "_terminalize_store_work_items", terminalize)
    selected_run = run()

    result = handler.execute(selected_run, interface(selected_run))

    assert result.status == "failed"
    assert client.calls == 1
    terminalize.assert_called_once_with(selected_run, "1", "SYNC_WFS_UNEXPECTED")
    assert selected_run.error_message == "WFS 结算采集未完成"


@pytest.mark.parametrize("partial", [False, True])
def test_detection_failure_preserves_published_collection(
    monkeypatch: pytest.MonkeyPatch,
    partial: bool,
) -> None:
    handler, session = configured_handler(FakeClient([]))
    selected_run = run()
    repository = WfsSettlementRepository(session)
    collection = repository.create_collection(
        run_id=selected_run.id,
        source_account_ref="primary",
        store_id="1",
        start_date=date(2026, 8, 19),
        end_date=date(2026, 10, 17),
    )

    def collect(*_args: object, **_kwargs: object) -> None:
        collection.collection_status = "partial" if partial else "verified"
        collection.error_code = V2_ORDER_REVIEW_CODE if partial else None
        collection.accepted_count = 231
        collection.verified_count = 231
        selected_run.records_written = 231

    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync.discover_walmart_stores",
        lambda *_args, **_kwargs: (WfsSettlementStore("primary", "1", "A", "1"),),
    )
    monkeypatch.setattr(WfsSettlementRepository, "create_collection", lambda *a, **k: collection)
    monkeypatch.setattr(handler, "_collect_store", collect)
    monkeypatch.setattr(
        WfsSettlementRepository,
        "isolated_skus",
        lambda *_args: frozenset({"SKU-B"}),
    )
    fail_collection = MagicMock()
    monkeypatch.setattr(WfsSettlementRepository, "fail_collection", fail_collection)
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync."
        "detect_store_from_persisted_evidence",
        MagicMock(side_effect=ValueError("WFS_DETECTION_TEST_FAILED")),
    )
    session.get.return_value = collection
    handler.repository.next_event_sequence.return_value = 1

    handler.execute(selected_run, interface(selected_run))

    fail_collection.assert_not_called()
    assert collection.collection_status == ("partial" if partial else "verified")
    assert collection.error_code == (V2_ORDER_REVIEW_CODE if partial else None)
    assert collection.verified_count == 231
    assert selected_run.records_written == 231
    assert selected_run.status == "failed"
    assert selected_run.error_code == "SYNC_WFS_DETECTION_FAILED"
    event = handler.repository.add_event.call_args.args[0]
    assert event.event_type == "wfs_detection_failed"
    assert event.safe_details["collection_id"] == str(collection.id)
