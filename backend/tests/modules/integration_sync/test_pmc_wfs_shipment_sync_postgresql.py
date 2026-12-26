"""PMC WFS shipment board PR-1 on a disposable PostgreSQL database (synthetic data only).

Opt-in: DOMESTIC_CHAIN_DB_TESTS=1 with the dedicated local ``domestic_chain_ci`` cluster; CI runs
this file in the「PMC WFS board PostgreSQL」job and fails on any skipped case. No provider is
called: every page comes from an in-memory fake client.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.integrations.lingxing.client import LingxingRawEnvelope
from app.integrations.lingxing.pmc_wfs_contracts import (
    WFS_SHIPMENT_LIST_ENDPOINT,
    WFS_SHIPPING_LIST_ENDPOINT,
)
from app.main import create_app
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.integration_sync.catalog import IntegrationCatalogService
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.integration_sync.execution import SyncRunExecutionService
from app.modules.integration_sync.handlers import lingxing_pmc_wfs_sync as module
from app.modules.integration_sync.handlers.lingxing_pmc_wfs_sync import (
    LingxingPmcWfsSyncHandler,
    LingxingWfsShipmentListSyncHandler,
    LingxingWfsShippingListSyncHandler,
    advisory_lock_key,
)
from app.modules.integration_sync.models import (
    ApiRawRequestRef,
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncLock,
    IntegrationSyncRun,
)
from app.modules.integration_sync.pmc_wfs_catalog import (
    PMC_WFS_SHIPMENT_SYNC_SPEC,
    PMC_WFS_SHIPPING_LIST_SYNC_SPEC,
    PMC_WFS_SYNC_INTERFACE_SPECS,
    PmcWfsSyncInterfaceSpec,
)
from app.modules.pmc_wfs.lingxing_models import (
    PMC_WFS_LINGXING_TABLES,
    LingxingShippingList,
    LingxingShippingListItem,
    LingxingShippingListLogistics,
    LingxingWfsShipment,
    LingxingWfsShipmentItem,
)
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic

ACCOUNT = "fixture-account"
NOW = datetime(2026, 10, 20, tzinfo=UTC)
WINDOW = (date(2026, 10, 1), date(2026, 10, 31))
PREVIOUS = "20261215_0123_settlement_profit_review_permissions"
MAPPED_SID = "880001"
MAPPED_STORE = "9001"


# --------------------------------------------------------------------------- fixtures
@pytest.fixture()
def engine() -> Iterator[sa.Engine]:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "pmcwfsboard")
    created = None
    try:
        upgraded = _alembic(url, database, "head")
        assert upgraded.returncode == 0, upgraded.stderr
        created = sa.create_engine(url.set(database=database), hide_parameters=True)
        yield created
    finally:
        if created is not None:
            created.dispose()
        drop_database(url, database)


@pytest.fixture()
def session(engine: sa.Engine) -> Iterator[Session]:
    with Session(engine) as value:
        yield value


class FakeClient:
    def __init__(self, pages: list[LingxingRawEnvelope]) -> None:
        self.pages = pages
        self.calls: list[dict[str, object]] = []

    def fetch_pmc_wfs_page(self, **kwargs: object) -> LingxingRawEnvelope:
        self.calls.append(kwargs)
        return self.pages.pop(0)


def good(msku: str, *, gtin: str = "00000000000011", received: str = "0") -> dict[str, JsonValue]:
    return {
        "msku": msku,
        "sku": f"{msku}-LOCAL",
        "product_name": "合成品",
        "gtin": gtin,
        "declare_num": "10",
        "shipments_num": "10",
        "received_num": received,
        "dameged_qty": "",
    }


def cargo(
    shipment_id: str,
    *,
    sid: str = MAPPED_SID,
    store_name: str = "ZZ0001-合成店铺",
    created: str = "2026-10-05 10:00:00",
    goods: list[dict[str, JsonValue]] | None = None,
    status: str = "RECEIVING_IN_PROGRESS",
    shipping_lists: list[str] | None = None,
) -> dict[str, JsonValue]:
    return {
        "id": f"id-{shipment_id}-{sid}",
        "in_bound_order_id": f"IB-{shipment_id}",
        "store_id": sid,
        "store_name": store_name,
        "cargo_code": shipment_id,
        "cargo_status": status,
        "status": 3,
        "status_name": "收货中",
        "logistics_code": "SYNFC1",
        "creator": "",
        "shipping_list_codes": cast(JsonValue, shipping_lists or []),
        "cargo_create_date": created,
        "update_date": "2026-10-06 09:30:00",
        "to_pending_time": "1759630000000",
        "cargo_good_list": cast(JsonValue, goods if goods is not None else [good("SYN-A")]),
    }


def sp_record(
    code: str, *, cargo_codes: list[str], logistics: list[tuple[str, str]]
) -> dict[str, JsonValue]:
    return {
        "shipping_code": code,
        "shipping_status": "已发货",
        "gmt_create": "2026-10-04 08:00:00",
        "delivery_time": "2026-10-06 12:00:00",
        "expected_arrival_time": "2026-11-01",
        "logistics_provider_id": "12",
        "shipping_first_lets": [{"price": "9.99"}],
        "shipping_logistics": cast(
            JsonValue,
            [
                {"logistics_number": number, "tracking_number": track, "transportation_cost": "1"}
                for number, track in logistics
            ],
        ),
        "shipping_goods": cast(
            JsonValue,
            [
                {
                    "cargo_code": cargo_code,
                    "store_id": MAPPED_SID,
                    "store_name": "ZZ0001-合成店铺",
                    "msku": "SYN-A",
                    "sku": "SYN-A-LOCAL",
                    "shipments_num": "10",
                    "box_num": "1",
                }
                for cargo_code in cargo_codes
            ],
        ),
    }


def page(
    rows: list[dict[str, JsonValue]], total: int, page_no: int, *, path: str
) -> LingxingRawEnvelope:
    payload = cast(JsonValue, {"code": 0, "data": {"records": rows, "total": str(total)}})
    return LingxingRawEnvelope(
        api_path=cast(Any, path),
        request_body_json={"offset": 0, "length": 2},
        response_json=payload,
        response_code=200,
        is_success=True,
        pulled_at=NOW,
        page_no=page_no,
        page_size=2,
        object_type="pmc_wfs_fixture",
        trace_id="trace-fixture",
        run_id="run-fixture",
        batch_id="work-fixture",
        attempt_no=1,
    )


def ship_page(rows: list[dict[str, JsonValue]], total: int | None = None, no: int = 1):  # noqa: ANN201
    return page(rows, len(rows) if total is None else total, no, path=WFS_SHIPMENT_LIST_ENDPOINT)


def sp_page(rows: list[dict[str, JsonValue]], total: int | None = None, no: int = 1):  # noqa: ANN201
    return page(rows, len(rows) if total is None else total, no, path=WFS_SHIPPING_LIST_ENDPOINT)


def bootstrap(session: Session, *, enable: bool = True) -> None:
    IntegrationCatalogService(session).bootstrap_pmc_wfs_shipment_governance(ACCOUNT)
    if enable:
        for spec in PMC_WFS_SYNC_INTERFACE_SPECS:
            interface, config = interface_and_config(session, spec)
            interface.outbound_enabled = True
            config.is_enabled = True
            config.page_size = 2
    session.commit()


def interface_and_config(
    session: Session, spec: PmcWfsSyncInterfaceSpec
) -> tuple[IntegrationInterface, IntegrationSyncConfig]:
    interface = session.scalar(
        sa.select(IntegrationInterface).where(
            IntegrationInterface.provider == "lingxing",
            IntegrationInterface.interface_key == spec.interface_key,
        )
    )
    assert interface is not None
    config = session.scalar(
        sa.select(IntegrationSyncConfig).where(IntegrationSyncConfig.interface_id == interface.id)
    )
    assert config is not None
    return interface, config


def new_run(
    session: Session,
    spec: PmcWfsSyncInterfaceSpec,
    *,
    status: str = "running",
    window: tuple[date, date] | None = WINDOW,
) -> tuple[IntegrationSyncRun, IntegrationInterface]:
    interface, config = interface_and_config(session, spec)
    run = IntegrationSyncRun(
        id=uuid4(),
        config_id=config.id,
        interface_id=interface.id,
        provider="lingxing",
        interface_key=spec.interface_key,
        source_account_ref=ACCOUNT,
        trigger_type="manual",
        status=status,
        idempotency_key=f"fixture-{uuid4().hex}",
        window_start=(
            datetime.combine(window[0], datetime.min.time(), UTC) if window is not None else None
        ),
        window_end=(
            datetime.combine(window[1], datetime.min.time(), UTC) if window is not None else None
        ),
        started_at=NOW if status == "running" else None,
    )
    session.add(run)
    session.commit()
    return run, interface


def add_store(session: Session, store_id: str, name: str, sid: str | None) -> None:
    session.add(
        LingxingStoreDimension(
            source_account_ref=ACCOUNT,
            platform_code_raw="10008",
            platform_code="walmart",
            store_id=store_id,
            store_name=name,
            sid=sid,
            synced_at=NOW,
        )
    )
    session.commit()


def sync(
    session: Session,
    handler: type[LingxingPmcWfsSyncHandler],
    pages: list[LingxingRawEnvelope],
    *,
    window: tuple[date, date] | None = WINDOW,
) -> tuple[IntegrationSyncRun, FakeClient, Any]:
    run, interface = new_run(session, handler.spec, window=window)
    client = FakeClient(pages)
    result = handler(session, client=client, now=lambda: NOW).execute(run, interface)
    session.refresh(run)
    return run, client, result


def shipments(session: Session) -> list[LingxingWfsShipment]:
    session.expire_all()
    return list(
        session.scalars(
            sa.select(LingxingWfsShipment).order_by(
                LingxingWfsShipment.shipment_id, LingxingWfsShipment.store_key
            )
        )
    )


def items(session: Session) -> list[LingxingWfsShipmentItem]:
    session.expire_all()
    return list(
        session.scalars(
            sa.select(LingxingWfsShipmentItem).order_by(
                LingxingWfsShipmentItem.shipment_id, LingxingWfsShipmentItem.msku
            )
        )
    )


# ------------------------------------------------------------------------------ tests
def test_empty_database_task_center_api_returns_200(engine: sa.Engine, session: Session) -> None:
    """空库（迁移到 head、没有任何同步数据）任务中心接口 200；登记后两个任务在、默认关闭。"""
    application = create_app()

    def database_session() -> Iterator[Session]:
        with Session(engine) as value:
            yield value

    application.dependency_overrides[get_db_session] = database_session
    application.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="synthetic-user",
        permissions=frozenset({"integrations:read", "page:data-center:task-center:view"}),
    )
    application.dependency_overrides[require_source_account_scope] = lambda: frozenset({ACCOUNT})
    client = TestClient(application)

    def interface_keys() -> dict[str, bool]:
        found: dict[str, bool] = {}
        for number in range(1, 50):
            response = client.get(
                "/api/integrations/interfaces",
                params={"provider": "lingxing", "page": number, "page_size": 100},
            )
            assert response.status_code == 200, response.text
            batch = response.json()["data"]["items"]
            found.update({row["interface_key"]: row["outbound_enabled"] for row in batch})
            if len(batch) < 100:
                return found
        raise AssertionError("too many interfaces")

    before = interface_keys()
    assert "wfsShipmentList" not in before and "wfsShippingList" not in before
    for table in PMC_WFS_LINGXING_TABLES:
        assert session.scalar(sa.text(f"select count(*) from {table}")) == 0

    bootstrap(session, enable=False)
    after = interface_keys()
    assert after["wfsShipmentList"] is False
    assert after["wfsShippingList"] is False
    for spec in PMC_WFS_SYNC_INTERFACE_SPECS:
        response = client.get(
            "/api/integrations/sync-configs",
            params={"provider": "lingxing", "interface_key": spec.interface_key},
        )
        assert response.status_code == 200, response.text
        rows = response.json()["data"]["items"]
        assert len(rows) == 1
        assert rows[0]["is_enabled"] is False
        assert rows[0]["schedule_enabled"] is False
        assert rows[0]["schedule_cron"] is None
        assert rows[0]["page_size"] == 200


def test_default_off_governance_never_reaches_the_client(session: Session) -> None:
    bootstrap(session, enable=False)
    run, interface = new_run(session, PMC_WFS_SHIPMENT_SYNC_SPEC, status="queued")
    SyncRunExecutionService(session).execute(run.id)
    session.refresh(run)
    assert (run.status, run.error_code) == ("failed", "SYNC_INTERFACE_DISABLED")
    # 接口开了、配置没开：处理器在发请求前停下
    interface.outbound_enabled = True
    session.commit()
    run2, _ = new_run(session, PMC_WFS_SHIPMENT_SYNC_SPEC)
    client = FakeClient([])
    result = LingxingWfsShipmentListSyncHandler(session, client=client).execute(run2, interface)
    assert (result.status, result.error_code) == ("failed", "SYNC_PMC_WFS_CONFIG_DISABLED")
    assert client.calls == []


def test_same_shipment_synced_twice_keeps_one_row(session: Session) -> None:
    """同一货件同步两次只一行；未映射店铺同步两次也只一行（#449 P3-1）。"""
    add_store(session, MAPPED_STORE, "ZZ0001-合成店铺", MAPPED_SID)
    bootstrap(session)
    rows = [cargo("SYN0001GDM"), cargo("SYN0002GDM", sid="880404", store_name="ZZ0404-合成")]
    first, client, result = sync(session, LingxingWfsShipmentListSyncHandler, [ship_page(rows, 2)])
    assert first.status == "succeeded", first.error_code
    assert result.records_written == 2 and result.records_changed == 2
    assert [call["offset"] for call in client.calls] == [0]
    assert {call["api_path"] for call in client.calls} == {WFS_SHIPMENT_LIST_ENDPOINT}
    before = {(row.shipment_id, row.store_key): row for row in shipments(session)}
    assert set(before) == {("SYN0001GDM", MAPPED_STORE), ("SYN0002GDM", "lx:880404")}
    unmapped = before[("SYN0002GDM", "lx:880404")]
    assert unmapped.store_id is None and unmapped.store_mapping_status == "unmapped"
    assert before[("SYN0001GDM", MAPPED_STORE)].lx_created_at == datetime(
        2026, 10, 5, 2, 0, tzinfo=UTC
    )
    first_changed = {key: row.content_changed_at for key, row in before.items()}
    first_seen = {key: row.last_seen_at for key, row in before.items()}

    second, _, result2 = sync(session, LingxingWfsShipmentListSyncHandler, [ship_page(rows, 2)])
    assert second.status == "succeeded", second.error_code
    assert result2.records_changed == 0
    after = shipments(session)
    assert len(after) == 2
    assert len(items(session)) == 2
    for row in after:
        key = (row.shipment_id, row.store_key)
        assert row.id == before[key].id
        assert row.content_changed_at == first_changed[key]  # 内容没变不动
        assert row.last_seen_at > first_seen[key]  # 每次同步都更新
        assert row.last_run_id == second.id

    # 已收数量变了 → 货件和商品行的 content_changed_at 都更新
    changed = [cargo("SYN0001GDM", goods=[good("SYN-A", received="10")]), rows[1]]
    third, _, result3 = sync(session, LingxingWfsShipmentListSyncHandler, [ship_page(changed, 2)])
    assert third.status == "succeeded", third.error_code
    assert result3.records_changed == 1
    by_key = {(row.shipment_id, row.store_key): row for row in shipments(session)}
    assert (
        by_key[("SYN0001GDM", MAPPED_STORE)].content_changed_at
        > first_changed[("SYN0001GDM", MAPPED_STORE)]
    )
    item = next(row for row in items(session) if row.shipment_id == "SYN0001GDM")
    assert (
        item.received_qty == 10
        and item.content_changed_at > first_changed[("SYN0001GDM", MAPPED_STORE)]
    )


def test_two_stores_syncing_the_same_shipment_id_do_not_collide(session: Session) -> None:
    """两家店（再加一家未映射）同一货件号、同一 MSKU / GTIN 同时进来，不撞唯一键。"""
    add_store(session, MAPPED_STORE, "ZZ0001-合成店铺", MAPPED_SID)
    add_store(session, "9002", "ZZ0002-合成店铺", "880002")
    bootstrap(session)
    rows = [
        cargo("SYNSAMEGDM"),
        cargo("SYNSAMEGDM", sid="880002", store_name="ZZ0002-合成店铺"),
        cargo("SYNSAMEGDM", sid="880404", store_name="ZZ0404-合成"),
        cargo("SYNSAMEGDM", sid="880405", store_name="ZZ0405-合成"),
    ]
    run, client, _ = sync(
        session,
        LingxingWfsShipmentListSyncHandler,
        [ship_page(rows[:2], 4), ship_page(rows[2:], 4, 2)],
    )
    assert run.status == "succeeded", run.error_code
    assert [call["offset"] for call in client.calls] == [0, 2]
    assert [row.store_key for row in shipments(session)] == [
        MAPPED_STORE,
        "9002",
        "lx:880404",
        "lx:880405",
    ]
    assert sorted((row.store_id or "", row.lingxing_store_id) for row in items(session)) == [
        ("", "880404"),
        ("", "880405"),
        ("9001", "880001"),
        ("9002", "880002"),
    ]


def test_vanished_shipment_and_item_are_kept_with_missing_since(session: Session) -> None:
    """窗口内消失的货件不删、记 missing_since；last_seen_at 停在最后一次看到；再出现清空。"""
    bootstrap(session)
    full = [
        cargo("SYNKEEPGDM", goods=[good("SYN-A"), good("SYN-B", gtin="00000000000022")]),
        cargo("SYNGONEGDM"),
    ]
    outside = cargo("SYNOLDGDM", created="2026-09-01 10:00:00")
    first, _, _ = sync(
        session,
        LingxingWfsShipmentListSyncHandler,
        [ship_page(full)],
    )
    assert first.status == "succeeded", first.error_code
    old_run, _, _ = sync(
        session,
        LingxingWfsShipmentListSyncHandler,
        [ship_page([outside])],
        window=(date(2026, 9, 1), date(2026, 9, 30)),
    )
    assert old_run.status == "succeeded", old_run.error_code
    seen_before = {row.shipment_id: row.last_seen_at for row in shipments(session)}

    shrunk = [cargo("SYNKEEPGDM", goods=[good("SYN-A")])]
    second, _, result = sync(session, LingxingWfsShipmentListSyncHandler, [ship_page(shrunk)])
    assert second.status == "succeeded", second.error_code
    assert result.records_missing == 1
    rows = {row.shipment_id: row for row in shipments(session)}
    assert set(rows) == {"SYNKEEPGDM", "SYNGONEGDM", "SYNOLDGDM"}  # 一行都不删
    assert rows["SYNGONEGDM"].missing_since is not None
    assert rows["SYNGONEGDM"].last_seen_at == seen_before["SYNGONEGDM"]
    assert rows["SYNKEEPGDM"].missing_since is None
    assert rows["SYNOLDGDM"].missing_since is None  # 窗口外的不动
    item_rows = {(row.shipment_id, row.msku): row for row in items(session)}
    assert len(item_rows) == 4  # 窗口外那张货件的 1 行商品也在
    assert item_rows[("SYNGONEGDM", "SYN-A")].missing_since is None  # 整张货件不见时商品行不另标
    assert item_rows[("SYNKEEPGDM", "SYN-B")].missing_since is not None
    assert item_rows[("SYNKEEPGDM", "SYN-A")].missing_since is None

    third, _, _ = sync(session, LingxingWfsShipmentListSyncHandler, [ship_page(full)])
    assert third.status == "succeeded", third.error_code
    assert all(row.missing_since is None for row in shipments(session))
    assert all(row.missing_since is None for row in items(session))


def test_shipping_list_links_shipment_and_logistics_numbers(session: Session) -> None:
    """发货单 ↔ 货件 ↔ 运单号：按货件号、发货单号能互相找到。"""
    add_store(session, MAPPED_STORE, "ZZ0001-合成店铺", MAPPED_SID)
    bootstrap(session)
    ship_run, _, _ = sync(
        session,
        LingxingWfsShipmentListSyncHandler,
        [ship_page([cargo("SYNLINKGDM", shipping_lists=["SP-SYN-1"]), cargo("SYNSOLOGDM")])],
    )
    assert ship_run.status == "succeeded", ship_run.error_code
    sp_run, client, result = sync(
        session,
        LingxingWfsShippingListSyncHandler,
        [
            sp_page(
                [
                    sp_record(
                        "SP-SYN-1",
                        cargo_codes=["SYNLINKGDM"],
                        logistics=[("LN-SYN-1", "TN-SYN-1"), ("LN-SYN-2", "")],
                    )
                ]
            )
        ],
    )
    assert sp_run.status == "succeeded", sp_run.error_code
    assert result.records_written == 1
    assert {call["api_path"] for call in client.calls} == {WFS_SHIPPING_LIST_ENDPOINT}
    session.expire_all()
    linked = session.execute(
        sa.select(
            LingxingShippingList.shipping_list_code,
            LingxingWfsShipment.shipment_id,
            LingxingShippingListLogistics.logistics_number,
        )
        .join(
            LingxingShippingListItem,
            LingxingShippingListItem.shipping_list_ref_id == LingxingShippingList.id,
        )
        .join(
            LingxingWfsShipment,
            sa.and_(
                LingxingWfsShipment.shipment_id == LingxingShippingListItem.cargo_code,
                LingxingWfsShipment.store_id == LingxingShippingListItem.store_id,
            ),
        )
        .join(
            LingxingShippingListLogistics,
            LingxingShippingListLogistics.shipping_list_ref_id == LingxingShippingList.id,
        )
        .order_by(LingxingShippingListLogistics.logistics_number)
    ).all()
    assert [tuple(row) for row in linked] == [
        ("SP-SYN-1", "SYNLINKGDM", "LN-SYN-1"),
        ("SP-SYN-1", "SYNLINKGDM", "LN-SYN-2"),
    ]
    shipment = session.scalar(
        sa.select(LingxingWfsShipment).where(LingxingWfsShipment.shipment_id == "SYNLINKGDM")
    )
    assert shipment is not None and shipment.shipping_list_codes == ["SP-SYN-1"]
    header = session.scalar(sa.select(LingxingShippingList))
    assert header is not None
    assert header.cargo_codes == ["SYNLINKGDM"]
    assert header.expected_arrival_at == datetime(2026, 10, 31, 16, 0, tzinfo=UTC)
    payload = str(header.payload_json)
    assert "shipping_first_lets" not in payload and "transportation_cost" not in payload

    # 运单号少了一个：不删、记 missing_since
    again, _, _ = sync(
        session,
        LingxingWfsShippingListSyncHandler,
        [
            sp_page(
                [
                    sp_record(
                        "SP-SYN-1", cargo_codes=["SYNLINKGDM"], logistics=[("LN-SYN-1", "TN-SYN-1")]
                    )
                ]
            )
        ],
    )
    assert again.status == "succeeded", again.error_code
    session.expire_all()
    numbers = {
        row.logistics_number: row.missing_since
        for row in session.scalars(sa.select(LingxingShippingListLogistics))
    }
    assert numbers["LN-SYN-1"] is None and numbers["LN-SYN-2"] is not None
    assert session.scalar(sa.select(sa.func.count()).select_from(LingxingShippingList)) == 1


def test_store_mapped_later_rekeys_the_same_row(session: Session) -> None:
    bootstrap(session)
    first, _, _ = sync(
        session, LingxingWfsShipmentListSyncHandler, [ship_page([cargo("SYNMAPGDM")])]
    )
    assert first.status == "succeeded", first.error_code
    assert [row.store_key for row in shipments(session)] == [f"lx:{MAPPED_SID}"]
    original = shipments(session)[0].id
    add_store(session, MAPPED_STORE, "ZZ0001-合成店铺", MAPPED_SID)
    second, _, _ = sync(
        session, LingxingWfsShipmentListSyncHandler, [ship_page([cargo("SYNMAPGDM")])]
    )
    assert second.status == "succeeded", second.error_code
    rows = shipments(session)
    assert [(row.id, row.store_key, row.store_id) for row in rows] == [
        (original, MAPPED_STORE, MAPPED_STORE)
    ]
    assert [(row.store_id, row.store_mapping_status) for row in items(session)] == [
        (MAPPED_STORE, "mapped")
    ]


@pytest.mark.parametrize(
    ("pages", "error"),
    [
        (
            [ship_page([cargo("SYN1GDM"), cargo("SYN2GDM")], 3), ship_page([], 3, 2)],
            "SYNC_PMC_WFS_INCOMPLETE_PAGE",
        ),
        (
            [
                ship_page([cargo("SYN1GDM"), cargo("SYN2GDM")], 3),
                ship_page([cargo("SYN3GDM")], 4, 2),
            ],
            "SYNC_PMC_WFS_TOTAL_CHANGED",
        ),
        ([ship_page([cargo("SYN1GDM"), cargo("SYN2GDM")], 1)], "SYNC_PMC_WFS_TOTAL_MISMATCH"),
        (
            [ship_page([{**cargo("SYN1GDM"), "cargo_code": ""}])],
            "SYNC_PMC_WFS_RECORD_INVALID",
        ),
    ],
)
def test_failed_run_writes_no_ods_rows_but_keeps_raw(
    session: Session, pages: list[LingxingRawEnvelope], error: str
) -> None:
    bootstrap(session)
    good_run, _, _ = sync(
        session, LingxingWfsShipmentListSyncHandler, [ship_page([cargo("SYN9GDM")])]
    )
    assert good_run.status == "succeeded"
    before = [(row.id, row.content_changed_at, row.last_seen_at) for row in shipments(session)]
    bad, _, result = sync(session, LingxingWfsShipmentListSyncHandler, pages)
    assert (bad.status, bad.error_code, result.status) == ("failed", error, "failed")
    assert [
        (row.id, row.content_changed_at, row.last_seen_at) for row in shipments(session)
    ] == before
    assert all(row.last_run_id == good_run.id for row in shipments(session))
    raw = session.scalar(
        sa.select(sa.func.count())
        .select_from(ApiRawRequestRef)
        .where(ApiRawRequestRef.run_id == bad.id)
    )
    assert raw and raw >= 1


def test_dirty_non_key_field_does_not_block_the_batch(session: Session) -> None:
    """#452 审核 P2：一张货件的时间 / 数量认不出，整批照样写入，该字段为空、行上记 warnings。"""
    bootstrap(session)
    dirty = cargo("SYNDIRTYGDM", goods=[{**good("SYN-A"), "received_num": "N/A"}])
    dirty["update_date"] = "2026-13-01"
    run, _, result = sync(
        session, LingxingWfsShipmentListSyncHandler, [ship_page([dirty, cargo("SYNCLEANGDM")])]
    )
    assert run.status == "succeeded", run.error_code
    assert result.records_written == 2
    assert result.records_with_warnings == 1
    rows = {row.shipment_id: row for row in shipments(session)}
    assert rows["SYNDIRTYGDM"].lx_updated_at is None
    assert rows["SYNDIRTYGDM"].lx_created_at is not None
    assert rows["SYNDIRTYGDM"].payload_json["parse_warnings"] == [
        {"field": "update_date", "raw": "2026-13-01"}
    ]
    assert "parse_warnings" not in rows["SYNCLEANGDM"].payload_json
    item = next(row for row in items(session) if row.shipment_id == "SYNDIRTYGDM")
    assert item.received_qty is None and item.declared_qty == 10
    assert item.payload_json["parse_warnings"] == [{"field": "received_num", "raw": "N/A"}]


def test_duplicate_records_across_pages_fail_without_writing_or_marking_missing(
    session: Session,
) -> None:
    """#452 刘云龙 P2-1：条数 = total 但同一货件出现两次（另一张没拉到）。

    整批失败，不写、不标缺失。
    """
    bootstrap(session)
    first, _, _ = sync(
        session,
        LingxingWfsShipmentListSyncHandler,
        [ship_page([cargo("SYNDUPAGDM"), cargo("SYNDUPBGDM")])],
    )
    assert first.status == "succeeded", first.error_code
    before = {
        row.shipment_id: (row.id, row.last_seen_at, row.missing_since) for row in shipments(session)
    }
    bad, _, result = sync(
        session,
        LingxingWfsShipmentListSyncHandler,
        # 一页两条（每页 2 条，页是满的），同一货件出现两次
        [ship_page([cargo("SYNDUPAGDM"), cargo("SYNDUPAGDM")], 2)],
    )
    assert (bad.status, bad.error_code) == ("failed", "SYNC_PMC_WFS_DUPLICATE_RECORDS")
    assert result.status == "failed"
    after = {
        row.shipment_id: (row.id, row.last_seen_at, row.missing_since) for row in shipments(session)
    }
    assert after == before  # SYNDUPBGDM 没被误标 missing_since，SYNDUPAGDM 也没被改写
    assert all(row.last_run_id == first.id for row in shipments(session))
    # 发货单同理：同一发货单号出现两次
    sp_bad, _, _ = sync(
        session,
        LingxingWfsShippingListSyncHandler,
        [
            sp_page(
                [
                    sp_record("SP-DUP-1", cargo_codes=["SYNDUPAGDM"], logistics=[]),
                    sp_record("SP-DUP-1", cargo_codes=["SYNDUPAGDM"], logistics=[]),
                ]
            )
        ],
    )
    assert (sp_bad.status, sp_bad.error_code) == ("failed", "SYNC_PMC_WFS_DUPLICATE_RECORDS")
    assert session.scalar(sa.select(sa.func.count()).select_from(LingxingShippingList)) == 0


def test_lease_lost_before_commit_writes_nothing(session: Session) -> None:
    """#452 刘云龙 P2-2：写库前租约已被回收 → 整批回滚，ODS 一行不写，批次失败。"""
    bootstrap(session)
    run, interface = new_run(session, PMC_WFS_SHIPMENT_SYNC_SPEC)
    guard_calls: list[str] = []

    def lost() -> None:
        guard_calls.append("guard")
        raise RuntimeError("SYNC_LOCK_LEASE_LOST")

    client = FakeClient([ship_page([cargo("SYNLEASEGDM")])])
    result = LingxingWfsShipmentListSyncHandler(session, client=client, commit_guard=lost).execute(
        run, interface
    )
    session.refresh(run)
    assert guard_calls == ["guard"]
    assert (result.status, result.error_code) == ("failed", "SYNC_PMC_WFS_LEASE_LOST")
    assert (run.status, run.error_code) == ("failed", "SYNC_PMC_WFS_LEASE_LOST")
    assert shipments(session) == []
    assert items(session) == []


def test_concurrent_run_for_same_interface_is_rejected_without_requests(
    session: Session, engine: sa.Engine
) -> None:
    bootstrap(session)
    key = advisory_lock_key(PMC_WFS_SHIPMENT_SYNC_SPEC.interface_key, ACCOUNT)
    with engine.connect() as holder:
        assert holder.scalar(sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
        run, interface = new_run(session, PMC_WFS_SHIPMENT_SYNC_SPEC)
        client = FakeClient([ship_page([cargo("SYN1GDM")])])
        result = LingxingWfsShipmentListSyncHandler(session, client=client).execute(run, interface)
        assert (result.status, result.error_code) == ("failed", "SYNC_PMC_WFS_CONCURRENT_RUN")
        assert client.calls == []
        # 另一个接口（发货单）不受影响
        sp_run, sp_interface = new_run(session, PMC_WFS_SHIPPING_LIST_SYNC_SPEC)
        sp_client = FakeClient([sp_page([])])
        sp_result = LingxingWfsShippingListSyncHandler(session, client=sp_client).execute(
            sp_run, sp_interface
        )
        assert sp_result.status == "succeeded", sp_result.error_code
        holder.execute(sa.text("SELECT pg_advisory_unlock_all()"))


def test_execution_layer_runs_default_window_and_releases_lease(
    session: Session, engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生产链路：SyncRunExecutionService → 租约 → 处理器（没给窗口用默认近 366 天）→ 放锁。"""
    bootstrap(session)
    fake = FakeClient([ship_page([cargo("SYNEXECGDM")])])

    @contextmanager
    def fake_client():  # type: ignore[no-untyped-def]
        yield fake

    monkeypatch.setattr(module, "_require_runtime", lambda settings: None)
    monkeypatch.setattr(module, "pmc_wfs_client", fake_client)
    run, _ = new_run(session, PMC_WFS_SHIPMENT_SYNC_SPEC, status="queued", window=None)
    SyncRunExecutionService(session).execute(run.id)
    session.expire_all()
    row = session.get(IntegrationSyncRun, run.id)
    assert row is not None and row.status == "succeeded", row.error_code if row else None
    assert session.scalar(sa.select(sa.func.count()).select_from(IntegrationSyncLock)) == 0
    call = fake.calls[0]
    start, end = cast(date, call["start_date"]), cast(date, call["end_date"])
    assert (end - start).days + 1 == 366
    assert end >= datetime.now(UTC).date()
    with engine.connect() as probe:
        key = advisory_lock_key(PMC_WFS_SHIPMENT_SYNC_SPEC.interface_key, ACCOUNT)
        assert probe.scalar(sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
        probe.execute(sa.text("SELECT pg_advisory_unlock_all()"))
    assert [row.shipment_id for row in shipments(session)] == ["SYNEXECGDM"]


def test_one_abnormal_timestamp_does_not_block_the_batch(session: Session) -> None:
    """#452 复审：领星回一个异常时间戳（超大数、0001 年），只这个字段记空 + warnings，整批照写。"""
    bootstrap(session)
    odd = cargo("SYNODDTSGDM")
    odd["update_date"] = "99999999999999999999"
    odd["to_pending_time"] = "0001-01-01 00:00:00"
    run, _, result = sync(
        session, LingxingWfsShipmentListSyncHandler, [ship_page([odd, cargo("SYNOKTSGDM")])]
    )
    assert run.status == "succeeded", run.error_code
    assert result.records_written == 2 and result.records_with_warnings == 1
    rows = {row.shipment_id: row for row in shipments(session)}
    assert rows["SYNODDTSGDM"].lx_updated_at is None
    assert rows["SYNODDTSGDM"].to_pending_at is None
    assert {w["field"] for w in rows["SYNODDTSGDM"].payload_json["parse_warnings"]} == {
        "update_date",
        "to_pending_time",
    }
    assert rows["SYNOKTSGDM"].lx_updated_at is not None


def test_same_msku_from_two_stores_in_one_shipping_list_stays_apart(session: Session) -> None:
    """#452 复审：同一发货单里 A 店发 3 件、B 店发 7 件同一 MSKU，分两行各记各的，不并到 A 店。"""
    bootstrap(session)
    record = sp_record("SP-SYN-2STORE", cargo_codes=[], logistics=[])
    record["shipping_goods"] = cast(
        JsonValue,
        [
            {
                "cargo_code": "",
                "store_id": sid,
                "store_name": name,
                "msku": "SYN-A",
                "sku": "SYN-A-LOCAL",
                "shipments_num": qty,
            }
            for sid, name, qty in (
                ("880101", "ZZ0101-合成店A", "3"),
                ("880102", "ZZ0102-合成店B", "7"),
            )
        ],
    )
    run, _, _ = sync(session, LingxingWfsShippingListSyncHandler, [sp_page([record])])
    assert run.status == "succeeded", run.error_code
    session.expire_all()
    rows = session.scalars(sa.select(LingxingShippingListItem)).all()
    assert sorted((row.lingxing_store_id, row.shipped_qty) for row in rows) == [
        ("880101", 3),
        ("880102", 7),
    ]
    assert {row.lingxing_store_key for row in rows} == {"880101", "880102"}
    # 再同步一次：还是两行，不新增、不标缺失
    again, _, _ = sync(session, LingxingWfsShippingListSyncHandler, [sp_page([record])])
    assert again.status == "succeeded", again.error_code
    session.expire_all()
    rows = session.scalars(sa.select(LingxingShippingListItem)).all()
    assert len(rows) == 2 and all(row.missing_since is None for row in rows)


def test_expired_lease_is_neither_renewed_nor_written(
    session: Session, engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#452 复审：租约已过期但还没被清理掉，执行层不续租，整批失败、ODS 一行不写。"""
    bootstrap(session)

    class ExpiringClient(FakeClient):
        def fetch_pmc_wfs_page(self, **kwargs: object) -> LingxingRawEnvelope:
            with engine.begin() as other:  # 拉数期间租约到期（回收任务还没来得及清理）
                other.execute(
                    sa.text(
                        "UPDATE gov_integration_sync_locks SET "
                        "acquired_at = now() - interval '10 minutes', "
                        "heartbeat_at = now() - interval '10 minutes', "
                        "expires_at = now() - interval '1 minute'"
                    )
                )
            return super().fetch_pmc_wfs_page(**kwargs)

    fake = ExpiringClient([ship_page([cargo("SYNEXPIREDGDM")])])

    @contextmanager
    def fake_client():  # type: ignore[no-untyped-def]
        yield fake

    monkeypatch.setattr(module, "_require_runtime", lambda settings: None)
    monkeypatch.setattr(module, "pmc_wfs_client", fake_client)
    run, _ = new_run(session, PMC_WFS_SHIPMENT_SYNC_SPEC, status="queued")
    SyncRunExecutionService(session).execute(run.id)
    session.expire_all()
    row = session.get(IntegrationSyncRun, run.id)
    assert row is not None
    assert (row.status, row.error_code) == ("failed", "SYNC_PMC_WFS_LEASE_LOST")
    assert len(fake.calls) == 1
    assert shipments(session) == [] and items(session) == []


# --------------------------------------------------------------------------- migration
def test_migration_upgrades_from_empty_matches_orm_and_downgrade_is_guarded() -> None:
    """迁移从空库升级到 head、和 ORM 一致；空表可 downgrade 再 upgrade；有数据拒绝 downgrade。"""
    url = admin_url()
    database = create_database(url, "pmcwfsmig")
    created = None
    try:
        config = Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
        head = ScriptDirectory.from_config(config).get_current_head()
        assert head is not None
        upgraded = _alembic(url, database, "head")
        assert upgraded.returncode == 0, upgraded.stderr
        created = sa.create_engine(url.set(database=database), hide_parameters=True)
        _assert_schema_matches_orm(created)
        with created.connect() as connection:
            assert (
                connection.scalars(sa.text("select version_num from alembic_version")).one() == head
            )

    finally:
        if created is not None:
            created.dispose()
        drop_database(url, database)

    # Keep the head/ORM check above. Exercise the shipment rollback on a separate
    # database before the forward-only order price migration, without deleting prices.
    head = "20261225_0148_permissions_only"
    database = create_database(url, "pmcwfsrollback")
    created = None
    try:
        upgraded = _alembic(url, database, head)
        assert upgraded.returncode == 0, upgraded.stderr
        created = sa.create_engine(url.set(database=database), hide_parameters=True)
        _assert_schema_matches_orm(created)
        down = _alembic(url, database, PREVIOUS, command="downgrade")
        assert down.returncode == 0, down.stderr
        names = set(sa.inspect(created).get_table_names())
        assert names.isdisjoint(PMC_WFS_LINGXING_TABLES)
        assert "gov_integration_sync_runs" in names  # 只删本迁移的表

        again = _alembic(url, database, head)
        assert again.returncode == 0, again.stderr
        _assert_schema_matches_orm(created)

        with Session(created) as session:
            bootstrap(session)
            run, _, _ = sync(
                session, LingxingWfsShipmentListSyncHandler, [ship_page([cargo("SYNMIGGDM")])]
            )
            assert run.status == "succeeded", run.error_code
        blocked = _alembic(url, database, PREVIOUS, command="downgrade")
        assert blocked.returncode != 0
        assert "rollback blocked" in blocked.stderr
        with created.connect() as connection:
            assert (
                connection.scalars(sa.text("select version_num from alembic_version")).one() == head
            )
            assert (
                connection.scalar(sa.text("select count(*) from ods_lingxing_wfs_shipments")) == 1
            )
    finally:
        if created is not None:
            created.dispose()
        drop_database(url, database)


def _assert_schema_matches_orm(engine: sa.Engine) -> None:
    inspector = sa.inspect(engine)
    models = {
        model.__tablename__: model.__table__
        for model in (
            LingxingWfsShipment,
            LingxingWfsShipmentItem,
            LingxingShippingList,
            LingxingShippingListItem,
            LingxingShippingListLogistics,
        )
    }
    assert set(models) == set(PMC_WFS_LINGXING_TABLES)
    for name, table in models.items():
        columns = {column["name"]: column for column in inspector.get_columns(name)}
        assert set(columns) == set(table.c.keys()), name
        for column in table.c:
            assert columns[column.name]["nullable"] == column.nullable, (name, column.name)
        uniques = {item["name"] for item in inspector.get_unique_constraints(name)}
        assert uniques == {
            constraint.name
            for constraint in table.constraints
            if isinstance(constraint, sa.UniqueConstraint)
        }, name
        checks = {item["name"] for item in inspector.get_check_constraints(name)}
        assert checks == {
            constraint.name
            for constraint in table.constraints
            if isinstance(constraint, sa.CheckConstraint)
        }, name
        indexes = {
            item["name"]
            for item in inspector.get_indexes(name)
            if not item.get("duplicates_constraint")
        }
        assert indexes == {index.name for index in table.indexes}, name
        foreign = {item["name"] for item in inspector.get_foreign_keys(name)}
        assert foreign == {fk.name for fk in table.foreign_key_constraints}, name
        assert inspector.get_pk_constraint(name)["name"] == f"pk_{name}"
