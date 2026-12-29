"""WFS 待创建货件 · 列表（Rocky 2026-12-08，第一期 C2a，迁移 0114）。

Unit tests run everywhere; database tests need the disposable domestic_chain_ci cluster
(DOMESTIC_CHAIN_DB_TESTS=1; the CI "Domestic chain" job), never the dev or production database.
Accounts, stores and packing orders are synthetic (``seed`` of the packing-fee tests).
"""

import importlib.util
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.base import Base
from app.db.model_registry import register_productlist_sync_models
from app.db.session import get_db_session
from app.main import create_app
from app.modules.iam.permission_catalog_v2 import PERMISSION_DEFINITIONS, PERMISSION_KEYS
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_domestic import packing_service
from app.modules.pmc_domestic.warehouse_models import PackingBoxSet
from app.modules.pmc_domestic.warehouse_schemas import CustomsCommand
from app.modules.pmc_domestic.warehouse_service import WarehouseService
from app.modules.pmc_wfs import pending_router
from app.modules.pmc_wfs.board import CreationRows, RowQuery
from app.modules.pmc_wfs.creation_models import (
    WfsBoxHold,
    WfsCreation,
    WfsCreationTicket,
)
from app.modules.pmc_wfs.pending import PENDING_OVERDUE_DAYS, PendingReader, packed_days
from app.modules.pmc_wfs.pending_router import CREATE_PERMISSION, VIEW_PERMISSION
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee import seed
from tests.modules.pmc_domestic.test_packing_fee_migration import table_structure

MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "20261208_0114_wfs_pending_creation.py"
)
HEAD_0114 = "20261208_0114_wfs_pending_creation"
BEFORE_0114 = "20261208_0113_wfs_store_settings"
TABLES = (
    "ops_wfs_creation_operations",
    "ops_wfs_creation_tickets",
    "ops_wfs_box_holds",
    "evt_wfs_creation_events",
)


def _migration():
    spec = importlib.util.spec_from_file_location("wfs_pending_creation_0114", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ----- unit -----------------------------------------------------------------------------------


def test_permissions_are_in_the_catalog_and_the_migration():
    rows = {row[0]: row for row in _migration().PERMISSIONS}
    assert set(rows) == {VIEW_PERMISSION, CREATE_PERMISSION}
    assert set(rows) <= PERMISSION_KEYS
    risk = {d.permission_key: d.risk_level for d in PERMISSION_DEFINITIONS}
    assert risk[CREATE_PERMISSION] == "high" == rows[CREATE_PERMISSION][5]
    assert risk[VIEW_PERMISSION] == "normal" == rows[VIEW_PERMISSION][5]


def test_packed_days_counts_beijing_calendar_days():
    today = datetime(2026, 12, 8).date()
    # 2026-12-04 17:00 UTC = 2026-12-05 01:00 北京 → 3 天
    assert packed_days(datetime(2026, 12, 4, 17, 0, tzinfo=UTC), today) == 3
    assert packed_days(datetime(2026, 12, 4, 15, 0, tzinfo=UTC), today) == 4
    assert packed_days(None, today) is None
    assert PENDING_OVERDUE_DAYS == 3


# ----- database -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def wfs_engine():
    """One disposable database at alembic head for this module; dropped afterwards."""
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "wfs_pending")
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


@pytest.fixture
def db(wfs_engine, monkeypatch):
    monkeypatch.setattr(packing_service, "database_write_allowed", lambda env, url: True)
    with wfs_engine.connect() as conn:
        outer = conn.begin()
        session = Session(
            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        try:
            yield session
        finally:
            session.close()
            outer.rollback()


def _hold(db, order, lines, ordinals=((0, 1),)):
    """Hold boxes of ``order`` on one synthetic ticket (C2b writes these; here by hand)."""
    op = WfsCreation(
        order_id=order.id,
        source_account_ref=order.source_account_ref,
        store_id=order.store_id,
        idempotency_key=uuid4(),
        request_hash="0" * 64,
        snapshot={"order": {"pk": order.pk, "is_test": True}},
        actor_uid="fixture",
        state="QUEUED",
    )
    db.add(op)
    db.flush()
    ticket = WfsCreationTicket(
        operation_id=op.id, number=1, state="QUEUED", allocation={}, result={}
    )
    db.add(ticket)
    db.flush()
    for index, ordinal in ordinals:
        db.add(
            WfsBoxHold(
                ticket_id=ticket.id,
                order_id=order.id,
                box_line_id=lines[index].id,
                box_version=1,
                box_ordinal=ordinal,
            )
        )
    db.flush()
    return op, ticket


def test_migration_0114_matches_orm(wfs_engine):
    register_productlist_sync_models()
    orm = f"wfs_orm0114_{uuid4().hex[:12]}"
    try:
        with wfs_engine.begin() as c:
            c.execute(text(f'CREATE SCHEMA "{orm}"'))
        with wfs_engine.begin() as c:
            # public stays on the path so the foreign keys find the domestic tables; checkfirst
            # must be off, otherwise create_all sees the migrated public tables and skips them.
            c.execute(text(f'SET LOCAL search_path TO "{orm}", public'))
            Base.metadata.create_all(
                c, tables=[Base.metadata.tables[n] for n in TABLES], checkfirst=False
            )
        with wfs_engine.connect() as c:
            assert table_structure(c, "public", TABLES) == table_structure(c, orm, TABLES)
            for key, *_ in _migration().PERMISSIONS:
                count = c.scalar(
                    text("select count(*) from app_permissions where permission_key = :k"),
                    {"k": key},
                )
                assert count == 1
    finally:
        with wfs_engine.begin() as c:
            assert orm.startswith("wfs_orm0114_")
            c.execute(text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))


def test_completed_order_is_pending_until_every_box_is_held(db):
    account, order, _box, lines = seed(db)
    reader = PendingReader(db, frozenset({account}), None)
    listed = CreationRows(reader).list(RowQuery())
    assert [r.order_id for r in listed.items] == [str(order.id)]
    row = listed.items[0]
    assert row.status == "pending" and row.pending.available_boxes == 2
    assert row.pending.available_units == 10 and not row.pending.blocked_reasons
    assert listed.counts.pending == 1

    _hold(db, order, lines, ordinals=((0, 1),))
    listed = CreationRows(reader).list(RowQuery())
    pending = [r for r in listed.items if r.kind == "pending"]
    assert pending[0].pending.available_boxes == 1 and pending[0].pending.occupied_boxes == 1
    shipments = [r for r in listed.items if r.kind == "shipment"]
    assert len(shipments) == 1 and shipments[0].status == "submitting"

    _hold(db, order, lines, ordinals=((1, 1),))
    listed = CreationRows(reader).list(RowQuery(statuses=["pending"]))
    assert listed.items == []


def _ticket(db, order, state):
    """One synthetic confirmed ticket in ``state`` whose snapshot carries the order identity."""
    op = WfsCreation(
        order_id=order.id,
        source_account_ref=order.source_account_ref,
        store_id=order.store_id,
        idempotency_key=uuid4(),
        request_hash="0" * 64,
        snapshot={
            "order": {
                "pk": order.pk,
                "sku": order.sku,
                "item_id": order.item_id,
                "gtin": order.snapshot_json["gtin"],
                "msku": order.snapshot_json["msku"],
                "is_test": True,
            }
        },
        actor_uid="fixture",
        state=state,
    )
    db.add(op)
    db.flush()
    db.add(WfsCreationTicket(operation_id=op.id, number=1, state=state, allocation={}, result={}))
    db.flush()


@pytest.mark.parametrize(
    "keyword",
    ["123456", "00000000000001", "TEST-MSKU", "TEST-SKU"],
    ids=["item", "gtin", "msku", "sku"],
)
def test_item_id_and_gtin_find_the_order_in_every_status(db, keyword):
    account, order, _box, _lines = seed(db)
    for state in ("QUEUED", "FAILED", "SUCCEEDED"):
        _ticket(db, order, state)
    reader = PendingReader(db, frozenset({account}), None)
    found = CreationRows(reader).list(RowQuery(keyword=keyword))
    assert sorted(r.status for r in found.items) == ["created", "failed", "pending", "submitting"]
    assert {r.order_id for r in found.items} == {str(order.id)}
    assert CreationRows(reader).list(RowQuery(keyword="NO-SUCH-ITEM")).total == 0


def test_other_accounts_and_stores_are_not_listed(db):
    account, order, _box, _lines = seed(db)
    assert CreationRows(PendingReader(db, frozenset({"other"}), None)).list(RowQuery()).total == 0
    outside = PendingReader(db, frozenset({account}), frozenset({"another-store"}))
    assert CreationRows(outside).list(RowQuery()).total == 0
    inside = PendingReader(db, frozenset({account}), frozenset({order.store_id}))
    assert CreationRows(inside).list(RowQuery()).total == 1


def test_orders_packed_before_the_start_date_are_not_listed(db):
    account, order, box, _lines = seed(db)
    packed = datetime(2026, 12, 7, 15, 30, tzinfo=UTC)  # 北京 2026-12-07 23:30
    db.get(PackingBoxSet, box.id).completed_at = packed
    db.flush()
    scope = frozenset({account})
    on_the_day = PendingReader(db, scope, None, pending_from=date(2026, 12, 7))
    assert CreationRows(on_the_day).list(RowQuery()).total == 1
    later = PendingReader(db, scope, None, pending_from=date(2026, 12, 8))
    assert CreationRows(later).list(RowQuery()).total == 0


def test_packed_three_days_ago_is_flagged_overdue(db):
    account, order, box, _lines = seed(db)
    reader = PendingReader(db, frozenset({account}), None)
    assert CreationRows(reader).list(RowQuery()).counts.overdue == 0
    row = db.get(PackingBoxSet, box.id)
    row.completed_at = datetime.now(UTC) - timedelta(days=PENDING_OVERDUE_DAYS, hours=1)
    db.flush()
    listed = CreationRows(reader).list(RowQuery(only_overdue=True))
    assert listed.counts.overdue == 1 and listed.items[0].pending.overdue is True


def test_domestic_box_changes_are_refused_once_boxes_are_held(db):
    account, order, _box, lines = seed(db)
    _hold(db, order, lines)
    svc = WarehouseService(db)
    with pytest.raises(ApiError) as caught:
        svc.command(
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
    assert caught.value.status_code == 409
    assert caught.value.details == {"reason": "WFS_BOXES_OCCUPIED"}


def test_routes_need_the_page_permission(db, monkeypatch):
    account, order, _box, _lines = seed(db)
    monkeypatch.setattr(pending_router, "store_scope", lambda session, actor: None)
    monkeypatch.setattr(pending_router, "pending_from", lambda: date(2026, 1, 1))
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({account})
    actor = {"value": Principal(user_id="1", permissions=frozenset())}
    app.dependency_overrides[get_optional_principal] = lambda: actor["value"]
    prefix = "/api/pmc/wfs/pending-packing"
    with TestClient(app) as client:
        assert client.get(prefix + "/rows").status_code == 403
        assert client.get(prefix + "/options").status_code == 403
        actor["value"] = Principal(user_id="1", permissions=frozenset({VIEW_PERMISSION}))
        listed = client.get(prefix + "/rows", params={"statuses": ["pending"]})
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert [r["order_id"] for r in body["data"]["items"]] == [str(order.id)]
        assert body["meta"]["creation_enabled"] is False
        assert body["meta"]["can_create"] is False
        assert body["meta"]["can_view_store_settings"] is False
        assert body["meta"]["pending_from"] == "2026-01-01"
        assert client.get(prefix + "/options").status_code == 200
        actor["value"] = Principal(
            user_id="1", permissions=frozenset({VIEW_PERMISSION, CREATE_PERMISSION})
        )
        assert client.get(prefix + "/rows").json()["meta"]["can_create"] is True


def test_rows_reject_unknown_query_values(db, monkeypatch):
    account, *_ = seed(db)
    monkeypatch.setattr(pending_router, "store_scope", lambda session, actor: None)
    monkeypatch.setattr(pending_router, "pending_from", lambda: date(2026, 1, 1))
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({account})
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        user_id="1", permissions=frozenset({VIEW_PERMISSION})
    )
    with TestClient(app) as client:
        path = "/api/pmc/wfs/pending-packing/rows"
        shipped = client.get(path, params={"statuses": ["shipped"]})
        assert shipped.status_code == 200 and shipped.json()["data"]["counts"]["shipped"] == 0
        bad = client.get(path, params={"statuses": ["unsupported"]})
        assert bad.status_code == 422


def test_downgrade_0114_refuses_when_rows_were_written():
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "wfs0114_rows")
    try:
        upgraded = _alembic(url, database, HEAD_0114)
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with Session(engine) as s:
                _account, order, _box, lines = seed(s)
                _hold(s, order, lines)
                s.commit()
        finally:
            engine.dispose()
        refused = _alembic(url, database, BEFORE_0114, command="downgrade")
        assert refused.returncode != 0
        assert "written after 0113; refusing to drop" in refused.stderr, refused.stderr
        assert _version(url, database) == [HEAD_0114]
    finally:
        drop_database(url, database)


def test_downgrade_0114_on_untouched_database_succeeds_and_upgrades_again():
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "wfs0114_clean")
    try:
        upgraded = _alembic(url, database, HEAD_0114)
        assert upgraded.returncode == 0, upgraded.stderr
        downgraded = _alembic(url, database, BEFORE_0114, command="downgrade")
        assert downgraded.returncode == 0, downgraded.stderr
        assert _version(url, database) == [BEFORE_0114]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as c:
                for table in TABLES:
                    assert c.scalar(text(f"select to_regclass('public.{table}')")) is None
                for key, *_ in _migration().PERMISSIONS:
                    count = c.scalar(
                        text("select count(*) from app_permissions where permission_key = :k"),
                        {"k": key},
                    )
                    assert count == 0
        finally:
            engine.dispose()
        again = _alembic(url, database, HEAD_0114)
        assert again.returncode == 0, again.stderr
        assert _version(url, database) == [HEAD_0114]
    finally:
        drop_database(url, database)


def test_sp_evidence_is_per_shipment_and_before_filters(wfs_engine, monkeypatch):
    # Sync uses an independent advisory-lock connection on the disposable test engine.
    with Session(wfs_engine, expire_on_commit=False) as session:
        _verify_sp(session, monkeypatch)


def _verify_sp(db, monkeypatch):
    from tests.modules.integration_sync import test_pmc_wfs_shipment_sync_postgresql as lx

    account, order, _, _ = seed(db)
    order.store_id = lx.MAPPED_STORE
    monkeypatch.setattr(lx, "ACCOUNT", account)
    lx.bootstrap(db)
    lx.add_store(db, order.store_id, "ZZ0001-合成店铺", lx.MAPPED_SID)
    lx.sync(
        db,
        lx.LingxingWfsShipmentListSyncHandler,
        [lx.ship_page([lx.cargo("S1", shipping_lists=["SP1", "SPX"]), lx.cargo("S2")])],
    )
    sp1 = lx.sp_record("SP1", cargo_codes=["S1", "S2"], logistics=[("L1", "T1")])
    sp2 = lx.sp_record("SP2", cargo_codes=["S2"], logistics=[])
    sp2["shipping_status"] = "待发货"
    void = lx.sp_record("SPX", cargo_codes=["S1"], logistics=[("DEAD", "VOIDTRACK")])
    void["shipping_status"] = "已作废"
    sp1["actual_delivery_time"] = "2026-10-05 16:00:00"
    lx.sync(
        db,
        lx.LingxingWfsShippingListSyncHandler,
        [lx.sp_page([sp1, sp2], total=3), lx.sp_page([void], total=3, no=2)],
    )
    reader = CreationRows(PendingReader(db, frozenset({account}), None))
    historical = reader.list(RowQuery(created_only=True, keyword="T1", page_size=1))
    assert historical.total == 2 and historical.created_counts.attention == 0
    row = reader.list(RowQuery(created_only=True, keyword="S1")).items[0]
    assert row.source == "lingxing" and row.ticket is None and row.label_state is None
    assert row.status == "shipped" and row.shipping.dispatches[0].numbers == ["L1", "T1"]
    assert row.fc == "SYNFC1" and row.shipment_units == 10 and row.shipment_boxes is None
    assert row.history_items[0].msku == "SYN-A" and row.sku == "SYN-A-LOCAL"
    assert "_history_account" not in row.model_dump()
    assert reader.list(RowQuery(created_only=True, label_filter="attention")).total == 0
    assert reader.list(RowQuery(created_only=True, keyword="VOIDTRACK")).total == 0
    assert reader.list(RowQuery(created_only=True, created_to="2026-10-04")).total == 0
    assert reader.list(RowQuery(statuses=["created", "shipped"])).total == 0
    _ticket(db, order, "SUCCEEDED")
    ticket = db.scalar(sa.select(WfsCreationTicket))
    ticket.result = {"shipments": {"S1": {}, "S2": {}, "S3": {}}}
    db.flush()
    reader = CreationRows(PendingReader(db, frozenset({account}), None))
    result = reader.list(RowQuery(statuses=["shipped"]))
    created = reader.list(RowQuery(created_only=True, dispatch_filter="linked"))
    assert created.created_counts.model_dump() == {
        "all": 3,
        "shipped": 1,
        "linked": 1,
        "unlinked": 1,
        "attention": 3,
    }
    assert [r.shipment_id for r in created.items] == ["S2"]
    assert created.items[0].source == "system"
    assert all(
        r.source == "system"
        for r in reader.list(RowQuery(created_only=True, created_to="2026-10-05")).items
    )
    assert result.counts.shipped == 1 and result.counts.created == 2
    assert [r.shipment_id for r in result.items] == ["S1"]
    assert result.items[0].shipping.dispatches[0].numbers == ["L1", "T1"]
    assert [d.code for d in result.items[0].shipping.dispatches] == ["SP1"]
    assert result.items[0].shipping.dispatches[0].shipped_at.day == 5
    assert reader.list(RowQuery(keyword="VOIDTRACK")).total == 0
    assert reader.list(RowQuery(keyword="T1")).total == 2
    assert reader.list(RowQuery(keyword="S1")).total == 1
    for accounts, stores in (({account}, frozenset({"other"})), ({"other"}, None)):
        hidden = CreationRows(PendingReader(db, frozenset(accounts), stores))
        assert hidden.list(RowQuery(keyword="SP1")).total == 0
        assert hidden.list(RowQuery(created_only=True)).created_counts.all == 0
    assert reader.list(RowQuery(keyword="S2")).items[0].shipping.message == "部分发货"
    assert reader.list(RowQuery(keyword="S3")).items[0].shipping.message == "等待领星同步"
    db.scalar(
        sa.select(lx.LingxingShippingListItem).filter_by(cargo_code="S1", shipping_list_code="SP1")
    ).missing_since = lx.NOW
    db.flush()
    assert reader.list(RowQuery(statuses=["shipped"])).total == 0
