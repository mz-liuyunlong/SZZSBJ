"""WFS 货件看板 PR-4 在一次性 PostgreSQL 上（合成数据，不调任何外部接口）。

和 PR-1 同一个隔离库作业（「PMC WFS board PostgreSQL」，DOMESTIC_CHAIN_DB_TESTS=1，不许跳过）。
货件 / 发货单用 PR-1 的处理器和假客户端写入，看板按 PRP PR-4 §2 计算并发布。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.integration_sync.handlers.lingxing_pmc_wfs_sync import (
    LingxingWfsShipmentListSyncHandler,
    LingxingWfsShippingListSyncHandler,
)
from app.modules.integration_sync.models import ApiRawRequestRef, IntegrationSyncRun
from app.modules.pmc_wfs import board_router, board_tasks
from app.modules.pmc_wfs.board_builder import BoardBuilder, current_publication
from app.modules.pmc_wfs.board_models import (
    WfsBoardPublication,
    WfsProductBoardRow,
    WfsShipmentBoardRow,
    WfsShipmentItemBoardRow,
)
from app.modules.pmc_wfs.board_sources import (
    BoardSources,
    NotConnectedZhongyi,
    SourceStatus,
    WalmartShipmentFacts,
)
from app.modules.warehouse_wfs.inventory_flow_models import WfsCostValuationFlowOds
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic
from tests.modules.integration_sync.test_pmc_wfs_shipment_sync_postgresql import (
    ACCOUNT,
    MAPPED_SID,
    MAPPED_STORE,
    add_store,
    bootstrap,
    cargo,
    good,
    ship_page,
    sp_page,
    sp_record,
    sync,
)

VIEW = "page:pmc:wfs-shipment-board:view"
PREFIX = "/api/pmc/wfs"
CLOCK = datetime(2026, 10, 20, 4, 0, tzinfo=UTC)  # 北京 2026-10-20 12:00
TODAY = date(2026, 10, 20)
REVISION = "20261223_0133_pmc_wfs_shipment_board"
PREVIOUS = "20261223_0132_domestic_packing_print_kind"


@pytest.fixture()
def engine() -> Iterator[sa.Engine]:
    url = admin_url()  # 没设 DOMESTIC_CHAIN_DB_TESTS=1 就跳过；CI 作业里设了且不许跳过
    database = create_database(url, "pmcwfsboardpr4")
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


def build(db: Session, sources: BoardSources | None = None) -> WfsBoardPublication:
    kwargs = {"sources": sources} if sources is not None else {}
    BoardBuilder(db, clock=lambda: CLOCK, **kwargs).build()
    db.expire_all()
    current = current_publication(db)
    assert current is not None
    return current


def shipments_of(db: Session, publication: WfsBoardPublication) -> dict[str, WfsShipmentBoardRow]:
    rows = db.scalars(
        sa.select(WfsShipmentBoardRow).where(WfsShipmentBoardRow.publication_id == publication.id)
    )
    return {r.shipment_id: r for r in rows}


def items_of(db: Session, publication: WfsBoardPublication) -> list[WfsShipmentItemBoardRow]:
    return list(
        db.scalars(
            sa.select(WfsShipmentItemBoardRow).where(
                WfsShipmentItemBoardRow.publication_id == publication.id
            )
        )
    )


def paged(rows, maker):  # noqa: ANN001, ANN201
    """PR-1 的假接口每页 2 条（超了判 TOTAL_MISMATCH），多条记录按 2 条一页拆开。"""
    total = len(rows)
    return [maker(rows[i : i + 2], total=total, no=i // 2 + 1) for i in range(0, total, 2)]


def seed(db: Session, records: list[dict[str, JsonValue]], lists=None) -> None:  # noqa: ANN001
    add_store(db, MAPPED_STORE, "ZZ0001-合成店铺", MAPPED_SID)
    bootstrap(db)
    run, _, _ = sync(db, LingxingWfsShipmentListSyncHandler, paged(records, ship_page))
    assert run.status == "succeeded", run.error_code
    if lists is not None:
        sp, _, _ = sync(db, LingxingWfsShippingListSyncHandler, paged(lists, sp_page))
        assert sp.status == "succeeded", sp.error_code
    # 同步结束时间用的是真实时钟；对齐到本测试的时钟，免得「来源比发布新」永远成立
    db.execute(
        sa.update(IntegrationSyncRun).values(
            started_at=CLOCK - timedelta(hours=2), finished_at=CLOCK - timedelta(hours=1)
        )
    )
    db.commit()


def add_flow(db: Session, shipment_id: str, msku: str, qty: int, day: date) -> None:
    run = db.scalar(sa.select(IntegrationSyncRun).limit(1))
    ref = db.scalar(sa.select(ApiRawRequestRef).limit(1))
    assert run is not None and ref is not None
    ordinal = db.scalar(sa.select(sa.func.count()).select_from(WfsCostValuationFlowOds)) or 0
    db.add(
        WfsCostValuationFlowOds(
            run_id=run.id,
            raw_request_ref_id=ref.id,
            source_account_ref=ACCOUNT,
            source_item_ordinal=ordinal + 1000,
            window_start=day,
            window_end=day,
            is_current=True,
            date_local=datetime(day.year, day.month, day.day, 10, 0),
            business_date=day,
            store_code="ZZ0001",
            store_id=MAPPED_STORE,
            store_mapping_status="mapped",
            msku=msku,
            business_type="20",
            business_name="货件补货",
            quantity=qty,
            business_number=shipment_id,
            row_hash=uuid4().hex + uuid4().hex,
            payload_json={},
            observed_at=CLOCK,
        )
    )
    db.commit()


class FakeWalmart:
    def __init__(self, facts: dict[tuple[str, str], WalmartShipmentFacts]) -> None:
        self.facts = facts

    def status(self, session: Session) -> SourceStatus:
        return SourceStatus("ok", CLOCK - timedelta(hours=1))

    def shipments(self, session, keys):  # noqa: ANN001, ANN201
        return {k: v for k, v in self.facts.items() if k in set(keys)}


def client_for(db: Session, actor: dict[str, Principal]) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({ACCOUNT})
    app.dependency_overrides[get_optional_principal] = lambda: actor["value"]
    return TestClient(app)


# ------------------------------------------------------------------------------ tests
def test_empty_database_endpoints_return_200_and_unpublished(session: Session) -> None:
    actor = {"value": Principal(user_id="admin", permissions=frozenset({"*"}))}
    with client_for(session, actor) as client:
        for path in ("/shipments", "/products"):
            got = client.get(PREFIX + path)
            assert got.status_code == 200, got.text
            assert got.json()["data"] == {"items": [], "total": 0}
            assert got.json()["meta"]["published"] is False
        meta = client.get(PREFIX + "/board/meta")
        assert meta.status_code == 200 and meta.json()["data"]["published"] is False
        assert meta.json()["data"]["rules"]["fallback_days"] == {
            "west": 50,
            "central": 60,
            "east": 80,
        }


def test_publish_after_sync_and_republish_swaps_the_current_one(session: Session) -> None:
    seed(session, [cargo("SYNB1GDM", status="AWAITING_DELIVERY")])
    assert board_tasks.needs_build(session, CLOCK) == "first_publication"
    first = build(session)
    actor = {"value": Principal(user_id="admin", permissions=frozenset({"*"}))}
    with client_for(session, actor) as client:
        stores = client.get(PREFIX + "/board/meta").json()["data"]["stores"]
        row = client.get(PREFIX + "/shipments").json()["data"]["items"][0]
        assert row["store_name"]
        assert {"store_id": row["store_id"], "store_name": row["store_name"]} in stores
    assert board_tasks.needs_build(session, CLOCK) is None
    second = build(session)
    assert first.id != second.id
    current = session.scalars(
        sa.select(WfsBoardPublication).where(WfsBoardPublication.is_current.is_(True))
    ).all()
    assert [p.id for p in current] == [second.id]
    assert set(shipments_of(session, second)) == {"SYNB1GDM"}
    with pytest.raises(sa.exc.IntegrityError):  # 部分唯一索引：同时两份 current 被数据库拒
        session.execute(
            sa.update(WfsBoardPublication)
            .where(WfsBoardPublication.id == first.id)
            .values(is_current=True)
        )
        session.flush()
    session.rollback()


def test_failed_build_keeps_the_previous_publication(session: Session, monkeypatch) -> None:  # noqa: ANN001
    seed(session, [cargo("SYNB2GDM")])
    good_one = build(session)

    def boom(self, publication_id, today):  # noqa: ANN001, ANN202
        raise RuntimeError("synthetic")

    monkeypatch.setattr(BoardBuilder, "build_rows", boom)
    with pytest.raises(RuntimeError):
        BoardBuilder(session, clock=lambda: CLOCK).build()
    session.expire_all()
    assert current_publication(session).id == good_one.id
    failed = session.scalar(
        sa.select(WfsBoardPublication).where(WfsBoardPublication.status == "failed")
    )
    assert failed is not None and failed.error_code == "WFS_BOARD_BUILD_FAILED"


def test_range_cancelled_and_test_orders(session: Session) -> None:
    old = cargo("SYNOLDGDM", status="CLOSED")
    old["update_date"] = "2026-04-22 10:00:00"  # 关闭满 181 天（北京）
    recent = cargo("SYNRECENTGDM", status="CLOSED")
    recent["update_date"] = "2026-04-24 10:00:00"  # 179 天
    cancelled = cargo("SYNCANCELGDM", status="CANCELLED")
    test_order = cargo("SYNTESTGDM")
    test_order["in_bound_order_id"] = "PMC-TEST-ZZ0001-20261005-STD"
    seed(session, [old, recent, cancelled, test_order])
    pub = build(session)
    rows = shipments_of(session, pub)
    assert "SYNOLDGDM" not in rows and "SYNRECENTGDM" in rows
    assert rows["SYNCANCELGDM"].is_cancelled and rows["SYNTESTGDM"].is_test
    actor = {"value": Principal(user_id="admin", permissions=frozenset({"*"}))}
    with client_for(session, actor) as client:
        ids = {i["shipment_id"] for i in client.get(PREFIX + "/shipments").json()["data"]["items"]}
        assert ids == {"SYNRECENTGDM"}
        shown = client.get(PREFIX + "/shipments?show_cancelled=true&show_test=true").json()["data"]
        assert {i["shipment_id"] for i in shown["items"]} == {
            "SYNRECENTGDM",
            "SYNCANCELGDM",
            "SYNTESTGDM",
        }
        assert sum(d["total"] for d in shown["distribution"]) == 3
        assert sum(d["active"] for d in shown["distribution"]) == 1
        status = shown["items"][0]["destination_info"]["status"]
        filtered = client.get(
            PREFIX + "/shipments",
            params={
                "show_test": True,
                "show_cancelled": True,
                "route_status": status,
                "warehouse_kind": shown["items"][0]["destination_info"]["kind"],
                "page_size": 1,
            },
        ).json()["data"]
        assert len(filtered["items"]) == 1
        assert filtered["total"] == sum(
            i["destination_info"]["status"] == status for i in shown["items"]
        )
        assert client.get(PREFIX + "/shipments?page_size=201").status_code == 422


def test_shipping_list_link_shipped_and_lingxing_eta(session: Session) -> None:
    record = sp_record("SP-SYN-B", cargo_codes=["SYNLISTGDM"], logistics=[])
    record["arrival_time"] = "2026-11-03"
    seed(
        session,
        [
            cargo("SYNLISTGDM", status="AWAITING_DELIVERY"),
            cargo("SYNNOLISTGDM", status="AWAITING_DELIVERY"),
        ],
        lists=[record],
    )
    rows = shipments_of(session, build(session))
    linked = rows["SYNLISTGDM"]
    assert linked.main_shipping_list_code == "SP-SYN-B" and linked.shipped
    assert linked.ship_date == date(2026, 10, 6)
    assert (linked.arrival_date, linked.arrival_source) == (date(2026, 11, 3), "lingxing_eta")
    assert linked.in_transit
    # 没有发货单、待到货、实发 10（不是 0）→ 也算已发货
    assert rows["SYNNOLISTGDM"].shipped and rows["SYNNOLISTGDM"].main_shipping_list_code is None


def test_valid_primary_dispatch_and_actual_date(session: Session) -> None:
    void = sp_record("SP-A", cargo_codes=["SYNMIXGDM", "SYNVOIDGDM"], logistics=[])
    void["shipping_status"] = "已作废"
    void["arrival_time"] = "2026-11-03"
    waiting = sp_record("SP-B", cargo_codes=["SYNMIXGDM"], logistics=[])
    waiting["shipping_status"] = "待发货"
    later = sp_record("SP-C", cargo_codes=["SYNMIXGDM"], logistics=[])
    later["actual_delivery_time"] = "2026-10-08 13:00:00"
    first = sp_record("SP-D", cargo_codes=["SYNMIXGDM", "SYNPENDGDM"], logistics=[])
    first["actual_delivery_time"] = "2026-10-08 00:01:00"
    seed(
        session,
        [
            cargo("SYNMIXGDM"),
            cargo(
                "SYNVOIDGDM",
                status="AWAITING_DELIVERY",
                goods=[{**good("SYN-A"), "shipments_num": "0"}],
            ),
            cargo("SYNPENDGDM", status="PENDING_SHIPMENT_DETAILS"),
        ],
        lists=[void, waiting, later, first],
    )
    rows = shipments_of(session, build(session))
    mixed = rows["SYNMIXGDM"]
    assert mixed.main_shipping_list_code == "SP-D" and mixed.shipped
    assert mixed.other_shipping_list_codes == ["SP-C", "SP-B"]
    assert mixed.ship_date == date(2026, 10, 8)
    only_void = rows["SYNVOIDGDM"]
    assert only_void.main_shipping_list_code is None and not only_void.other_shipping_list_codes
    assert only_void.ship_date is None and only_void.arrival_date is None
    assert not only_void.shipped and not only_void.in_transit
    pending = rows["SYNPENDGDM"]
    assert pending.ship_date == mixed.ship_date and not pending.in_transit


def test_pending_details_or_zero_shipped_awaiting_is_not_shipped(session: Session) -> None:
    zero = cargo(
        "SYNZEROGDM", status="AWAITING_DELIVERY", goods=[{**good("SYN-A"), "shipments_num": "0"}]
    )
    pending = cargo("SYNPENDGDM", status="PENDING_SHIPMENT_DETAILS")
    seed(session, [zero, pending])
    rows = shipments_of(session, build(session))
    for key in ("SYNZEROGDM", "SYNPENDGDM"):
        assert not rows[key].shipped and not rows[key].in_transit
        assert rows[key].shipment_type == "normal" and rows[key].arrival_source == "none"


def test_listing_flow_first_date_negative_and_saleable(session: Session) -> None:
    seed(session, [cargo("SYNFLOWGDM", goods=[good("SYN-A", received="10")])])
    add_flow(session, "SYNFLOWGDM", "SYN-A", 6, date(2026, 10, 12))
    add_flow(session, "SYNFLOWGDM", "SYN-A", 4, date(2026, 10, 10))
    add_flow(session, "SYNFLOWGDM", "SYN-A", -2, date(2026, 10, 14))
    pub = build(session)
    (item,) = items_of(session, pub)
    assert item.first_listed_date == date(2026, 10, 10)
    assert item.listed_qty == 8 and item.listing_state == "receiving"
    assert item.saleable_date == date(2026, 10, 10)


def test_flow_history_floor_rules(session: Session) -> None:
    closed = cargo("SYNFLCLOSEDGDM", status="CLOSED", goods=[good("SYN-A", received="10")])
    open_received = cargo("SYNFLOPENGDM", goods=[good("SYN-B", received="5")])
    open_zero = cargo("SYNFLZEROGDM", goods=[good("SYN-C", received="0")])
    seed(session, [closed, open_received, open_zero])
    add_flow(
        session, "OTHERGDM", "SYN-Z", 1, date(2026, 10, 15)
    )  # 流水最早 10-15；货件都在 10-05 创建
    pub = build(session)
    assert pub.flow_history_floor == date(2026, 10, 15)
    items = {i.shipment_id: i for i in items_of(session, pub)}
    assert items["SYNFLCLOSEDGDM"].listed_date_unknown and items["SYNFLCLOSEDGDM"].listed_qty == 10
    assert items["SYNFLCLOSEDGDM"].saleable_date is None
    assert (
        items["SYNFLOPENGDM"].listing_state == "unknown"
        and items["SYNFLOPENGDM"].saleable_date is None
    )
    assert items["SYNFLZEROGDM"].listing_state == "not_listed"
    rows = shipments_of(session, pub)
    assert rows["SYNFLOPENGDM"].listing_unknown and pub.counts["listing_unknown"] == 1
    product = session.scalars(
        sa.select(WfsProductBoardRow).where(
            WfsProductBoardRow.publication_id == pub.id, WfsProductBoardRow.msku == "SYN-B"
        )
    ).one()
    assert product.seg_no_date == 10 and product.seg_overdue == 0


def test_walmart_sign_from_adapter_only_for_its_own_shipment(session: Session) -> None:
    record = sp_record("SP-SYN-W", cargo_codes=["SYNW1GDM", "SYNW2GDM"], logistics=[])
    seed(session, [cargo("SYNW1GDM"), cargo("SYNW2GDM")], lists=[record])
    fake = FakeWalmart(
        {(MAPPED_STORE, "SYNW1GDM"): WalmartShipmentFacts(signed=date(2026, 10, 18))}
    )
    pub = build(session, BoardSources(walmart=fake, zhongyi=NotConnectedZhongyi()))
    rows = shipments_of(session, pub)
    assert (rows["SYNW1GDM"].arrival_date, rows["SYNW1GDM"].arrival_source) == (
        date(2026, 10, 18),
        "walmart_signed",
    )
    assert rows["SYNW2GDM"].arrival_source != "walmart_signed"  # 同柜兄弟货件的签收不参与
    assert (
        pub.sources["walmart"]["state"] == "ok"
        and pub.sources["zhongyi"]["state"] == "not_connected"
    )


def test_walmart_reinbound_and_type_pending(session: Session) -> None:
    zero = {**good("SYN-A", received="7"), "shipments_num": "0"}
    reinbound = cargo("SYNREINGDM", status="CLOSED", goods=[zero])
    pending = cargo("SYNTYPEGDM", status="CLOSED", goods=[zero])
    seed(session, [reinbound, pending])
    fake = FakeWalmart(
        {
            (MAPPED_STORE, "SYNREINGDM"): WalmartShipmentFacts(signed=date(2026, 10, 7)),
            (MAPPED_STORE, "SYNTYPEGDM"): WalmartShipmentFacts(signed=date(2026, 10, 15)),
        }
    )
    rows = shipments_of(
        session, build(session, BoardSources(walmart=fake, zhongyi=NotConnectedZhongyi()))
    )
    assert (
        rows["SYNREINGDM"].shipment_type == "walmart_reinbound"
        and not rows["SYNREINGDM"].in_transit
    )
    assert rows["SYNTYPEGDM"].shipment_type == "type_pending"
    # 沃尔玛没接入 → 满足基本条件的都是「类型待确认」
    rows = shipments_of(session, build(session))
    assert {rows[k].shipment_type for k in ("SYNREINGDM", "SYNTYPEGDM")} == {"type_pending"}


def test_quantities_null_and_product_dimension(session: Session) -> None:
    lines = [
        {**good("SYN-A"), "shipments_num": "", "received_num": ""},
        good("SYN-B", gtin="00000000000028"),
    ]
    seed(
        session,
        [
            cargo("SYNQTYGDM", status="AWAITING_DELIVERY", goods=lines),
            cargo(
                "SYNQTY2GDM",
                status="AWAITING_DELIVERY",
                goods=[good("SYN-B", gtin="00000000000028")],
            ),
        ],
    )
    pub = build(session)
    row = shipments_of(session, pub)["SYNQTYGDM"]
    assert row.shipped_qty_missing and row.received_qty_missing
    assert row.shipped_qty == 20  # 实发空按申报（10）+ 另一行 10
    products = {
        p.item_key: p
        for p in session.scalars(
            sa.select(WfsProductBoardRow).where(WfsProductBoardRow.publication_id == pub.id)
        )
    }
    assert products["msku:SYN-B"].in_transit_shipments == 2  # 两张货件合计，ItemID 未知归 MSKU 行
    assert (
        sum(
            getattr(products["msku:SYN-B"], f"seg_{s}")
            for s in ("overdue", "d0_15", "d16_30", "d31_60", "over_60", "no_date")
        )
        == 20
    )


def test_retention_keeps_seven_published(session: Session) -> None:
    seed(session, [cargo("SYNKEEPGDM")])
    for _ in range(8):
        build(session)
    published = session.scalars(
        sa.select(WfsBoardPublication).where(WfsBoardPublication.status == "published")
    ).all()
    assert len(published) == 7
    kept = {p.id for p in published}
    orphans = session.scalar(
        sa.select(sa.func.count())
        .select_from(WfsShipmentBoardRow)
        .where(WfsShipmentBoardRow.publication_id.not_in(kept))
    )
    assert orphans == 0


def test_tick_merges_and_rebuilds_on_new_day(session: Session) -> None:
    seed(session, [cargo("SYNTICKGDM")])
    assert board_tasks.run_tick(session, CLOCK) == "first_publication"
    assert board_tasks.run_tick(session, CLOCK) == "up_to_date"
    next_noon = CLOCK + timedelta(days=1)
    assert board_tasks.run_tick(session, next_noon) == "new_day_fallback"
    session.expire_all()
    assert current_publication(session).as_of_date == TODAY + timedelta(days=1)


def test_permissions_and_store_scope(session: Session, monkeypatch) -> None:  # noqa: ANN001
    seed(session, [cargo("SYNPERMGDM")])
    build(session)
    actor = {"value": Principal(user_id="7", permissions=frozenset())}
    with client_for(session, actor) as client:
        assert client.get(PREFIX + "/shipments").status_code == 403
        actor["value"] = Principal(user_id="7", permissions=frozenset({VIEW}))
        monkeypatch.setattr(board_router, "store_scope", lambda db, who: frozenset({"other"}))
        assert client.get(PREFIX + "/shipments").json()["data"]["total"] == 0
        assert client.get(f"{PREFIX}/shipments/{MAPPED_STORE}/SYNPERMGDM").status_code == 404
        monkeypatch.setattr(board_router, "store_scope", lambda db, who: frozenset({MAPPED_STORE}))
        assert client.get(PREFIX + "/shipments").json()["data"]["total"] == 1
        detail = client.get(f"{PREFIX}/shipments/{MAPPED_STORE}/SYNPERMGDM")
        assert detail.status_code == 200 and len(detail.json()["data"]["items"]) == 1
        assert client.get(PREFIX + "/products").json()["data"]["total"] == 1
        client.app.dependency_overrides[require_source_account_scope] = lambda: frozenset({"other"})
        for path in ("/shipments", "/products"):
            assert client.get(PREFIX + path).json()["data"]["total"] == 0
        assert client.get(PREFIX + "/board/meta").json()["data"]["counts"]["shipments"] == 0
        assert client.get(f"{PREFIX}/shipments/{MAPPED_STORE}/SYNPERMGDM").status_code == 404
    granted = session.scalar(
        sa.text("select count(*) from app_role_permissions where permission_key = :k"), {"k": VIEW}
    )
    assert granted == 0  # 迁移只登记、不授权
    assert (
        session.scalar(
            sa.text("select count(*) from app_permissions where permission_key = :k"), {"k": VIEW}
        )
        == 1
    )


def test_migration_downgrade_refused_when_granted_and_clean_otherwise() -> None:
    url = admin_url()
    database = create_database(url, "pmcwfsboardmig")
    engine_ = None
    try:
        assert _alembic(url, database, REVISION).returncode == 0
        engine_ = sa.create_engine(url.set(database=database), hide_parameters=True)
        with engine_.begin() as c:
            role = c.scalar(sa.text("select id from app_roles limit 1"))
            assert role is not None
            c.execute(
                sa.text(
                    "insert into app_role_permissions (role_id, permission_key, created_at) "
                    "values (:r, :k, now())"
                ),
                {"r": role, "k": VIEW},
            )
        refused = _alembic(url, database, PREVIOUS, command="downgrade")
        assert refused.returncode != 0 and "refusing to remove it" in refused.stderr
        with engine_.begin() as c:
            c.execute(
                sa.text("delete from app_role_permissions where permission_key = :k"), {"k": VIEW}
            )
        down = _alembic(url, database, PREVIOUS, command="downgrade")
        assert down.returncode == 0, down.stderr
        with engine_.connect() as c:
            assert c.scalar(sa.text("select to_regclass('public.mart_wfs_shipment_board')")) is None
            assert (
                c.scalar(
                    sa.text("select count(*) from app_permissions where permission_key = :k"),
                    {"k": VIEW},
                )
                == 0
            )
        assert _alembic(url, database, REVISION).returncode == 0
    finally:
        if engine_ is not None:
            engine_.dispose()
        drop_database(url, database)


def test_management_tracks_only_authorized_matching_shipments(session, monkeypatch):
    from app.modules.pmc_wfs import pending_router
    from app.modules.pmc_wfs.board import CreationRows, RowQuery
    from app.modules.pmc_wfs.pending import PendingReader

    seed(
        session,
        [cargo("MATCHGDM", status="AWAITING_DELIVERY"), cargo("CANCELGDM", status="CANCELLED")],
    )
    query = RowQuery(created_only=True, page_size=1)
    reader = PendingReader(session, frozenset({ACCOUNT}), frozenset({MAPPED_STORE}))
    rows = CreationRows(reader)
    initial = rows.list(query, can_track=True)
    assert initial.total == 2 and initial.items[0].tracking is None
    pub = build(session)
    mapped = shipments_of(session, pub)
    mapped["MATCHGDM"].inbound_order_id = "TEST-INBOUND"
    session.flush()
    assert rows.list(query).items[0].tracking is None
    result = rows.list(query, can_track=True)
    assert result.total == 2 and sum(d.total for d in result.distribution) == 2
    assert sum(d.active for d in result.distribution) == 1
    search = RowQuery(created_only=True, keyword="TEST-INBOUND", status_group="awaiting")
    (hit,) = rows.list(search, can_track=True).items
    assert hit.shipment_id == "MATCHGDM"
    assert hit.tracking.arrival_date == mapped["MATCHGDM"].arrival_date
    assert not rows.list(search).items
    mapped["MATCHGDM"].source_account_ref = "different"
    session.flush()
    assert not rows.list(search, can_track=True).items
    mapped["MATCHGDM"].source_account_ref = ACCOUNT
    session.commit()
    actor = {"value": Principal("7", frozenset({pending_router.VIEW_PERMISSION}))}
    monkeypatch.setattr(pending_router, "store_scope", lambda *_: frozenset({MAPPED_STORE}))
    with client_for(session, actor) as client:
        path = PREFIX + "/pending-packing/rows?created_only=true"
        assert all(not i["tracking"] for i in client.get(path).json()["data"]["items"])
        actor["value"] = Principal(
            "7", frozenset({pending_router.VIEW_PERMISSION, board_router.VIEW})
        )
        assert all(i["tracking"] for i in client.get(path).json()["data"]["items"])
        actor["value"] = Principal("7", frozenset({board_router.VIEW}))
        assert client.get(path).status_code == 403
