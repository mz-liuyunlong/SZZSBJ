"""领星 WFS 结算 V2 空结果。

只有 totalCount 字段存在且明确为 null、dataList 为空、顶层 total 为 0 的页才按 0 条；
totalCount 字段缺失仍判失败，不能被标成采集成功，也不能在重试时被跳过。
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import JsonValue

from app.core.config import Settings
from app.integrations.lingxing.client import LingxingRawEnvelope
from app.integrations.lingxing.security import canonical_json
from app.integrations.lingxing.wfs_settlement_v2_client import (
    WFS_V2_ENDPOINT,
    v2_page_succeeded,
    v2_page_total,
)
from app.modules.integration_sync.handlers.lingxing_wfs_settlement_v2_sync import (
    LingxingWfsSettlementV2SyncHandler,
)
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    IntegrationSyncRunWorkItem,
    RawRetentionPolicy,
)
from app.modules.integration_sync.wfs_catalog import WFS_SETTLEMENT_V2_SPEC
from app.modules.integration_sync.wfs_recovery import WfsResumePage, select_resume_stores
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.models import WfsSettlementCollection
from app.modules.warehouse_wfs.settlement_repository import WfsSettlementRepository
from app.modules.warehouse_wfs.store_discovery import WfsSettlementStore

V1_MODULE = "app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync"
V2_MODULE = "app.modules.integration_sync.handlers.lingxing_wfs_settlement_v2_sync"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
EMPTY_ROWS_HASH = sha256(canonical_json([]).encode()).hexdigest()


# ---------- 合成返回（字段名与类型按 2026-12-15 生产实测，值为合成） ----------


def empty_page(**data_extra: JsonValue) -> dict[str, JsonValue]:
    no_rows: list[JsonValue] = []
    no_config: list[JsonValue] = []
    no_errors: list[JsonValue] = []
    data: dict[str, JsonValue] = {
        "configList": no_config,
        "dataList": no_rows,
        "total": None,
        "totalCount": None,
    }
    data.update(data_extra)
    return {
        "code": 0,
        "message": "success",
        "error_details": no_errors,
        "request_id": "synthetic",
        "response_time": "synthetic",
        "total": 0,
        "data": data,
    }


def page_with(**top: JsonValue) -> dict[str, JsonValue]:
    page = empty_page()
    page.update(top)
    return page


def page_without(key: str) -> dict[str, JsonValue]:
    page = empty_page()
    del cast(dict[str, JsonValue], page["data"])[key]
    return page


def missing_count_page() -> dict[str, JsonValue]:
    return page_without("totalCount")


def rows_page(rows: list[JsonValue], total: int) -> dict[str, JsonValue]:
    no_config: list[JsonValue] = []
    data: dict[str, JsonValue] = {
        "configList": no_config,
        "dataList": rows,
        "totalCount": total,
    }
    return {"code": 0, "message": "success", "total": total, "data": data}


def v2_row(
    uid: str,
    store_id: str,
    *,
    txn: str,
    order: str,
    qty: int = 0,
    fee: str = "0",
) -> dict[str, JsonValue]:
    profit: dict[str, JsonValue] = {"commonSalesVolume": qty, "walmartWfsDeliveryFee": fee}
    return {
        "storeId": store_id,
        "platformCode": "10008",
        "currency": "USD",
        "uniqueId": uid,
        "msku": "SKU-1",
        "platformOrderNo": order,
        "settlementTime": "2026-11-27",
        "transactionType": txn,
        "fulfilmentType": "平台发货",
        "profitItems": profit,
    }


def uid_row(uid: str) -> dict[str, JsonValue]:
    return {"uniqueId": uid}


def order_rows(store_id: str, count: int) -> list[JsonValue]:
    """每单一条销售行（数量 1）+ 一条费用行（-6.95）。"""
    rows: list[JsonValue] = []
    for index in range(1, count + 1):
        order = f"order-{store_id}-{index}"
        rows.append(v2_row(f"sale-{store_id}-{index}", store_id, txn="销售", order=order, qty=1))
        rows.append(
            v2_row(f"fee-{store_id}-{index}", store_id, txn="其他", order=order, fee="-6.95")
        )
    return rows


# ---------- 纯函数：判定口子 ----------


def test_explicit_null_empty_page_counts_as_zero() -> None:
    assert v2_page_total(empty_page()) == 0
    assert v2_page_total(empty_page(total=0)) == 0
    assert v2_page_total(page_without("total")) == 0
    assert v2_page_succeeded(WFS_V2_ENDPOINT, httpx.Response(200), empty_page())


def test_missing_total_count_fails() -> None:
    page = missing_count_page()
    assert "totalCount" not in cast(dict[str, JsonValue], page["data"])
    assert v2_page_total(page) is None
    assert not v2_page_succeeded(WFS_V2_ENDPOINT, httpx.Response(200), page)


def test_integer_total_count_unchanged() -> None:
    rows: list[JsonValue] = [uid_row("a"), uid_row("b")]
    assert v2_page_total(rows_page(rows, 2)) == 2
    assert v2_page_total(page_with(code="0", total=None, data=rows_page([], 0)["data"])) == 0


ONE_ROW: list[JsonValue] = [uid_row("a")]
BAD_PAGES: list[JsonValue] = [
    missing_count_page(),  # totalCount 字段缺失
    page_without("dataList"),  # 列表缺失
    empty_page(dataList=ONE_ROW),  # null 但有行
    page_with(total=1),  # 顶层 total 不是整数 0
    page_with(total=None),
    page_with(total="0"),
    page_with(total=False),
    empty_page(total=3),  # data.total 与 0 冲突
    empty_page(total="0"),
    empty_page(totalCount="0"),  # totalCount 不是整数
    empty_page(totalCount=True),
    empty_page(totalCount=-1),
    page_with(code=100),  # 失败码
    page_with(data=None),  # 结构不对
    None,
]


@pytest.mark.parametrize("payload", BAD_PAGES)
def test_other_null_or_bad_counts_stay_invalid(payload: JsonValue) -> None:
    assert v2_page_total(payload) is None
    assert not v2_page_succeeded(WFS_V2_ENDPOINT, httpx.Response(200), payload)


def test_empty_result_wrong_endpoint_rejected() -> None:
    endpoint = "/basicOpen/multiplatform/profit/report/order"
    assert not v2_page_succeeded(endpoint, httpx.Response(200), empty_page())


def test_resume_anchor_accepts_only_explicit_null_empty_page() -> None:
    anchor = WfsResumePage(uuid4(), uuid4(), 0, 0, EMPTY_ROWS_HASH)
    assert anchor.matches(empty_page())
    assert not anchor.matches(missing_count_page())
    assert not anchor.matches(empty_page(dataList=ONE_ROW))


# ---------- 处理器级：整店采集 ----------


class FakeV2Client:
    """按店铺依次返回合成页；成功与否用与真实客户端相同的 v2_page_succeeded 判定。"""

    def __init__(self, pages: dict[str, list[dict[str, JsonValue]]]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, int, int]] = []

    def fetch_wfs_settlement_page(
        self,
        *,
        store_id: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
        msku: str | None = None,
        order_numbers: tuple[str, ...] = (),
    ) -> LingxingRawEnvelope:
        self.calls.append((store_id, offset, length))
        payload = self.pages[store_id].pop(0)
        ok = v2_page_succeeded(WFS_V2_ENDPOINT, httpx.Response(200), payload)
        return LingxingRawEnvelope(
            api_path="/basicOpen/finance/settlement/profitList",
            response_json=payload,
            response_code=200,
            is_success=ok,
            error_code=None if ok else "PROVIDER_ERROR",
            error_message=None if ok else "Lingxing provider reported failure",
            pulled_at=NOW,
            page_no=page_no,
            page_size=length,
            store_id=store_id,
            object_type="wfs_settlement_profit_order_v2",
            trace_id="trace-fixture",
            run_id="run-fixture",
            batch_id="work-fixture",
            attempt_no=1,
        )


@dataclass
class Outcome:
    run: IntegrationSyncRun
    status: str
    stores_completed: int
    stores_failed: int
    calls: list[tuple[str, int, int]]
    collections: dict[str, WfsSettlementCollection]
    facts: dict[str, list[SettlementFeeRow]]
    events: list[IntegrationSyncRunEvent]
    work_items: list[IntegrationSyncRunWorkItem]
    detected: list[str]


def settings() -> Settings:
    return Settings.model_validate(
        {
            "APP_ENV": "test",
            "TEST_DATABASE_URL": "postgresql+psycopg://synthetic@db.invalid/synthetic",
            "WFS_AUTO_DETECT_ENABLED": True,
            "WFS_AUTO_CASE_CREATE_ENABLED": False,
            "WFS_SETTLEMENT_SCOPE_VERIFIED": True,
        }
    )


def new_run() -> IntegrationSyncRun:
    return IntegrationSyncRun(
        id=uuid4(),
        config_id=uuid4(),
        interface_id=uuid4(),
        provider="lingxing",
        interface_key="wfsProfitOrder",
        source_account_ref="primary",
        trigger_type="manual",
        status="running",
        idempotency_key=f"wfs-v2-fixture-{uuid4()}",
        window_start=date(2026, 11, 1),
        window_end=date(2026, 11, 30),
        work_items_total=0,
        work_items_succeeded=0,
        work_items_failed=0,
        records_seen=0,
        records_written=0,
    )


def v2_interface(run: IntegrationSyncRun) -> IntegrationInterface:
    return IntegrationInterface(
        id=run.interface_id,
        provider="lingxing",
        interface_key="wfsProfitOrder",
        display_name="WFS",
        method="POST",
        endpoint_path=WFS_SETTLEMENT_V2_SPEC.endpoint_path,
        request_kind="offset_page",
        handler_key=WFS_SETTLEMENT_V2_SPEC.handler_key,
        contract_version="v2",
        outbound_enabled=True,
    )


def stores_for(store_ids: list[str]) -> tuple[WfsSettlementStore, ...]:
    return tuple(WfsSettlementStore("primary", sid, f"store-{sid}", sid) for sid in store_ids)


def run_sync(
    monkeypatch: pytest.MonkeyPatch,
    pages: dict[str, list[dict[str, JsonValue]]],
    *,
    page_size: int = 2,
) -> Outcome:
    client = FakeV2Client(pages)
    session: Any = MagicMock()
    handler = LingxingWfsSettlementV2SyncHandler(
        session,
        client=client,
        settings=settings(),
        heartbeat=MagicMock(),
    )
    repo: Any = MagicMock()
    handler.repository = repo
    repo.get_config.return_value = IntegrationSyncConfig(
        id=uuid4(),
        interface_id=uuid4(),
        source_account_ref="primary",
        is_enabled=True,
        schedule_enabled=False,
        page_size=page_size,
        max_pages=10,
        max_attempts=2,
    )
    repo.get_retention_policy.return_value = RawRetentionPolicy(
        id=uuid4(),
        policy_key="lingxing-wfs-profit-order-v1",
        provider="lingxing",
        interface_key="wfsProfitOrder",
        hot_retention_days=365,
        archive_required=False,
        legal_hold=False,
        is_active=True,
    )
    repo.find_blob_by_hash.return_value = None
    repo.add_raw_blob.side_effect = lambda value: value
    repo.add_raw_request_ref.side_effect = lambda value: value
    repo.next_event_sequence.return_value = 1

    by_id: dict[UUID, WfsSettlementCollection] = {}
    facts: dict[UUID, list[SettlementFeeRow]] = {}
    current: list[UUID] = []
    detected: list[str] = []
    real_create = WfsSettlementRepository.create_collection

    def create(self: WfsSettlementRepository, **kwargs: Any) -> WfsSettlementCollection:
        collection = real_create(self, **kwargs)
        by_id[collection.id] = collection
        current.append(collection.id)
        return collection

    def upsert(
        self: WfsSettlementRepository,
        rows: tuple[SettlementFeeRow, ...],
        **kwargs: Any,
    ) -> int:
        assert kwargs["source_type"] == "lingxing_profit_order_v2"
        facts.setdefault(kwargs["collection_id"], []).extend(rows)
        return len(rows)

    def execute(statement: Any, *_args: Any, **_kwargs: Any) -> MagicMock:
        sql = str(statement)
        result = MagicMock()
        if "dim_walmart_listings" in sql:
            result.all.return_value = [("SKU-1", "item-1")]
        elif "fact_walmart_wfs_fee_actual" in sql:
            rows = facts.get(current[-1], [])
            result.all.return_value = [(row.source_line_ref, uuid4()) for row in rows]
        else:
            result.all.return_value = []
        return result

    def detect(*_args: Any, **kwargs: Any) -> SimpleNamespace:
        detected.append(str(kwargs["store_id"]))
        return SimpleNamespace(would_create=0)

    monkeypatch.setattr(WfsSettlementRepository, "create_collection", create)
    monkeypatch.setattr(WfsSettlementRepository, "upsert_rows", upsert)
    monkeypatch.setattr(
        WfsSettlementRepository, "reconcile_v2_order_reviews", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        f"{V1_MODULE}.discover_walmart_stores",
        lambda *_args, **_kwargs: stores_for(list(pages)),
    )
    monkeypatch.setattr(f"{V1_MODULE}.detect_store_from_persisted_evidence", detect)
    monkeypatch.setattr(
        f"{V2_MODULE}.select_resume_stores",
        lambda _session, _run, stores: (stores, 0),
    )
    session.get.side_effect = lambda _model, key: by_id.get(key)
    # finalize_collection 数已入库事实：按正在采集的那家店算。
    session.scalar.side_effect = lambda _statement: len(facts.get(current[-1], []))
    session.execute.side_effect = execute

    run = new_run()
    result = handler.execute(run, v2_interface(run))
    return Outcome(
        run=run,
        status=result.status,
        stores_completed=result.stores_completed,
        stores_failed=result.stores_failed,
        calls=client.calls,
        collections={c.store_id: c for c in by_id.values()},
        facts={by_id[key].store_id: rows for key, rows in facts.items()},
        events=[call.args[0] for call in repo.add_event.call_args_list],
        work_items=[item for call in repo.add_work_items.call_args_list for item in call.args[0]],
        detected=detected,
    )


def stores_left_for_retry(outcome: Outcome) -> set[str]:
    """把上一轮的事件和采集记录交给真实的续拉选店逻辑，看重试时还剩哪些店。"""
    parent = outcome.run
    retry = new_run()
    retry.interface_id = parent.interface_id
    retry.trigger_type = "retry"
    retry.retry_of_run_id = parent.id
    session: Any = MagicMock()
    session.get.side_effect = lambda _model, key: parent if key == parent.id else None
    session.scalar.return_value = None
    session.scalars.side_effect = [
        [e for e in outcome.events if e.event_type == "wfs_store_completed"],
        [e for e in outcome.events if e.event_type in {"wfs_store_failed", "wfs_detection_failed"}],
        list(outcome.collections.values()),
    ]
    selected, _ = select_resume_stores(session, retry, stores_for(sorted(outcome.collections)))
    return {store.store_id for store in selected}


def failure_codes(outcome: Outcome, store_id: str) -> list[str]:
    return [
        str(e.message_code)
        for e in outcome.events
        if e.event_type == "wfs_store_failed" and (e.safe_details or {}).get("store_id") == store_id
    ]


def test_explicit_null_empty_store_completes_without_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = run_sync(monkeypatch, {"101": [empty_page()]})

    assert outcome.status == "completed"
    assert outcome.run.status == "succeeded"
    assert outcome.calls == [("101", 0, 2)]
    collection = outcome.collections["101"]
    assert collection.collection_status == "verified"
    assert collection.expected_total == 0
    assert collection.captured_count == 0
    assert outcome.facts == {}
    assert outcome.detected == ["101"]


def test_missing_total_count_store_fails_and_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = run_sync(monkeypatch, {"101": [missing_count_page()]})

    assert outcome.status == "failed"
    assert outcome.stores_failed == 1
    assert outcome.run.status == "failed"
    assert outcome.run.error_code == "SYNC_WFS_ALL_STORES_FAILED"
    collection = outcome.collections["101"]
    assert collection.collection_status == "failed"
    assert collection.expected_total is None
    assert outcome.facts == {}
    assert outcome.detected == []
    assert [(w.status, w.error_code) for w in outcome.work_items] == [("failed", "PROVIDER_ERROR")]
    assert failure_codes(outcome, "101") == ["SYNC_WFS_V2_RESPONSE_FAILED"]
    assert stores_left_for_retry(outcome) == {"101"}


def test_normal_pages_and_fee_facts_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = order_rows("101", 2)
    outcome = run_sync(
        monkeypatch,
        {"101": [rows_page(rows[0:2], 4), rows_page(rows[2:4], 4)]},
    )

    assert outcome.status == "completed"
    assert outcome.calls == [("101", 0, 2), ("101", 2, 2)]
    collection = outcome.collections["101"]
    assert collection.collection_status == "verified"
    assert collection.expected_total == 4
    assert collection.accepted_count == 2
    facts = outcome.facts["101"]
    assert sorted(f.platform_order_no for f in facts) == ["order-101-1", "order-101-2"]
    assert {f.wfs_shipment_fee_amount for f in facts} == {Decimal("6.95")}
    assert {f.sales_num for f in facts} == {Decimal("1")}
    assert outcome.run.records_written == 2
    assert outcome.detected == ["101"]


@pytest.mark.parametrize(
    ("second_page", "code"),
    [
        (empty_page(), "SYNC_WFS_V2_TOTAL_CHANGED"),
        (rows_page([], 4), "SYNC_WFS_V2_INCOMPLETE_PAGE"),
        (missing_count_page(), "SYNC_WFS_V2_RESPONSE_FAILED"),
    ],
)
def test_empty_page_mid_pagination_still_fails_integrity(
    monkeypatch: pytest.MonkeyPatch,
    second_page: dict[str, JsonValue],
    code: str,
) -> None:
    rows = order_rows("101", 2)
    outcome = run_sync(monkeypatch, {"101": [rows_page(rows[0:2], 4), second_page]})

    assert outcome.status == "failed"
    assert outcome.calls == [("101", 0, 2), ("101", 2, 2)]
    assert outcome.collections["101"].collection_status == "failed"
    assert outcome.facts == {}
    assert outcome.detected == []
    assert failure_codes(outcome, "101") == [code]
    assert stores_left_for_retry(outcome) == {"101"}


def test_multi_store_empty_result_does_not_affect_other_stores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = run_sync(
        monkeypatch,
        {
            "101": [empty_page()],
            "102": [rows_page(order_rows("102", 1), 2)],
            "103": [missing_count_page()],
        },
    )

    assert outcome.status == "completed_with_warnings"
    assert (outcome.stores_completed, outcome.stores_failed) == (2, 1)
    assert outcome.run.error_code == "SYNC_WFS_STORE_PARTIAL"
    assert outcome.detected == ["101", "102"]
    assert outcome.collections["101"].collection_status == "verified"
    assert outcome.collections["102"].collection_status == "verified"
    assert outcome.collections["103"].collection_status == "failed"
    assert list(outcome.facts) == ["102"]
    assert outcome.facts["102"][0].wfs_shipment_fee_amount == Decimal("6.95")
    assert failure_codes(outcome, "103") == ["SYNC_WFS_V2_RESPONSE_FAILED"]
    # 合法空结果的店和正常店算完成；只有字段缺失的店留到重试。
    assert stores_left_for_retry(outcome) == {"103"}
