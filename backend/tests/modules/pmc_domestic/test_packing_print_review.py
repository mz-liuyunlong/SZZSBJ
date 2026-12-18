"""打印打包单次数、自定义耗材规格、打包费 TAB（Rocky 2026-11-05，迁移 0110）。

Unit tests run everywhere; database tests reuse the WFS throwaway-schema fixtures and need
run on the disposable domestic_chain_ci database (DOMESTIC_CHAIN_DB_TESTS=1; the CI "Domestic
chain" job) via the fixtures of test_packing_fee.
"""

import importlib.util
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.base import Base
from app.db.model_registry import register_productlist_sync_models
from app.db.session import get_db_session
from app.main import create_app
from app.modules.iam.permission_catalog_v2 import PERMISSION_KEYS
from app.modules.pmc_domestic import packing_service
from app.modules.pmc_domestic.packing_fee import CUSTOM_PERMISSION, PackingMaterialService
from app.modules.pmc_domestic.packing_fee_review import (
    EDIT_PERMISSION,
    REVIEW_PERMISSION,
    VIEW_PERMISSION,
    PackingFeeReviewService,
    month_range,
)
from app.modules.pmc_domestic.packing_print import record_prints
from app.modules.pmc_domestic.packing_reminders import unpriced_materials
from app.modules.pmc_domestic.warehouse_models import (
    PackingBoxSet,
    PackingFeeReview,
    PackingFeeReviewEvent,
    PackingLaborRate,
    PackingMaterial,
    PackingMaterialPrice,
)
from app.modules.pmc_domestic.warehouse_schemas import (
    FeeApproveCommand,
    FeeEditCommand,
    FeeQuery,
    MaterialCustomCreate,
    MaterialPriceCreate,
)
from app.modules.pmc_domestic.warehouse_service import WarehouseService
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee import (  # noqa: F401  (fixtures)
    TEST_BAG_PRICE,
    TEST_CARTON_PRICE,
    fee_db,
    fee_engine,
    materials,
    rebox,
    seed,
)
from tests.modules.pmc_domestic.test_packing_fee_migration import table_structure

VIEW = "page:pmc:domestic-warehouse-board:view"
MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "20261204_0110_domestic_packing_print_review.py"
)
NEW = (
    "ops_domestic_packing_print_logs",
    "ops_domestic_packing_fee_reviews",
    "ops_domestic_packing_fee_review_events",
)
MATERIALS = "ops_domestic_packing_materials"


def _migration():
    spec = importlib.util.spec_from_file_location("migration_0110_under_test", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_permissions_are_in_the_catalog_and_the_migration():
    keys = {f"action:pmc:domestic-warehouse-board:{a[0]}" for a in _migration().PERMISSIONS}
    assert keys == {CUSTOM_PERMISSION, VIEW_PERMISSION, EDIT_PERMISSION, REVIEW_PERMISSION}
    assert keys <= PERMISSION_KEYS


def test_month_range_is_beijing_calendar_month():
    start, end = month_range("2026-12")
    assert start.isoformat() == "2026-12-01T00:00:00+08:00"
    assert end.isoformat() == "2027-01-01T00:00:00+08:00"


def test_migration_0110_matches_orm(fee_engine):  # noqa: F811
    """The disposable head database (0110) vs the ORM for the three new tables + materials."""
    register_productlist_sync_models()
    orm = f"fee_orm0110_{uuid4().hex[:12]}"
    try:
        with fee_engine.begin() as c:
            assert c.scalar(text("select to_regclass('public.ops_domestic_packing_print_logs')"))
            c.execute(text(f'CREATE SCHEMA "{orm}"'))
        with fee_engine.begin() as c:
            c.execute(text(f'SET LOCAL search_path TO "{orm}"'))
            c.execute(
                text(
                    "CREATE TABLE ops_domestic_packing_orders "
                    "(LIKE public.ops_domestic_packing_orders INCLUDING ALL)"
                )
            )
            Base.metadata.create_all(c, tables=[Base.metadata.tables[n] for n in (*NEW, MATERIALS)])
        with fee_engine.connect() as c:
            assert table_structure(c, "public", (*NEW, MATERIALS)) == table_structure(
                c, orm, (*NEW, MATERIALS)
            )
    finally:
        with fee_engine.begin() as c:
            assert orm.startswith("fee_orm0110_")
            c.execute(text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))


# 升到 0110 为止测它的回滚（之后的迁移不归这个测试管；0111 起 head 不再是 0110）
HEAD_0110 = "20261204_0110_domestic_packing_print_review"
BEFORE_0110 = "20261204_0109_domestic_bags_per_box_limit"


def _write_after_0110(db, kind, order):
    """One row of each kind that 0110's downgrade must refuse to drop."""
    if kind == "print_log":
        # 库停在 0110，没有 0125 才加的 kind 列：不能用今天的 ORM 插，直接写 0110 时的列
        db.execute(
            text(
                "insert into ops_domestic_packing_print_logs"
                " (id, order_id, batch_id, printed_by, printed_at)"
                " values (:id, :order_id, :batch_id, 'fixture', now())"
            ),
            {"id": uuid4(), "order_id": order.id, "batch_id": uuid4()},
        )
    elif kind == "fee_review":
        db.add(
            PackingFeeReview(
                order_id=order.id, state="pending", box_set_version=1, updated_by="fixture"
            )
        )
    elif kind == "review_event":
        db.add(
            PackingFeeReviewEvent(
                order_id=order.id,
                action="edit",
                before={"state": "pending"},
                after={"state": "pending", "note": "x"},
                reason="fixture",
                actor="fixture",
            )
        )
    elif kind == "custom_material":
        material = db.scalar(select(PackingMaterial).limit(1))
        material.source, material.created_from_order_id = "warehouse_custom", order.id
    else:  # pragma: no cover - parametrize guard
        raise AssertionError(kind)
    db.commit()


ROLLBACK_BLOCKERS = ("print_log", "fee_review", "review_event", "custom_material")
ROLLBACK_COUNTS = {
    "print_log": "select count(*) from ops_domestic_packing_print_logs",
    "fee_review": "select count(*) from ops_domestic_packing_fee_reviews",
    "review_event": "select count(*) from ops_domestic_packing_fee_review_events",
    "custom_material": (
        "select count(*) from ops_domestic_packing_materials"
        " where source = 'warehouse_custom' and created_from_order_id is not null"
    ),
}


@pytest.mark.parametrize("kind", ROLLBACK_BLOCKERS)
def test_downgrade_0110_refuses_when_rows_were_written(kind, monkeypatch):
    """同 #390 P2 的标准：真实隔离库上证明 0110 有数据时回滚被拒绝、版本不变、行还在。"""
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, f"packing_0110_{kind}")
    try:
        upgraded = _alembic(url, database, HEAD_0110)
        assert upgraded.returncode == 0, upgraded.stderr
        assert _version(url, database) == [HEAD_0110]
        monkeypatch.setattr(packing_service, "database_write_allowed", lambda env, url: True)
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with Session(engine) as db:
                _account, order, _box, _lines = seed(db)
                _write_after_0110(db, kind, order)
            with engine.connect() as c:
                assert c.scalar(text(ROLLBACK_COUNTS[kind])) == 1
        finally:
            engine.dispose()
        refused = _alembic(url, database, BEFORE_0110, command="downgrade")
        assert refused.returncode != 0
        assert "written after 0109; refusing to drop" in refused.stderr, refused.stderr
        assert _version(url, database) == [HEAD_0110]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as c:
                assert c.scalar(text(ROLLBACK_COUNTS[kind])) == 1  # nothing was dropped
                for table in NEW:
                    assert c.scalar(text(f"select to_regclass('public.{table}')")) == table
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)


def test_downgrade_0110_on_untouched_database_succeeds_and_upgrades_again():
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "packing_0110_clean")
    try:
        upgraded = _alembic(url, database, HEAD_0110)
        assert upgraded.returncode == 0, upgraded.stderr
        downgraded = _alembic(url, database, BEFORE_0110, command="downgrade")
        assert downgraded.returncode == 0, downgraded.stderr
        assert _version(url, database) == [BEFORE_0110]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as c:
                for table in NEW:
                    assert c.scalar(text(f"select to_regclass('public.{table}')")) is None
                columns = {
                    col["name"]
                    for col in sa.inspect(c).get_columns("ops_domestic_packing_materials")
                }
                assert "source" not in columns and "created_from_order_id" not in columns
        finally:
            engine.dispose()
        again = _alembic(url, database, HEAD_0110)
        assert again.returncode == 0, again.stderr
        assert _version(url, database) == [HEAD_0110]
    finally:
        drop_database(url, database)


def _priced_order(db):
    """Fixture order completed in 2026-11 with 换箱 42×32×35 + 快递袋, labor rate filled."""
    account, order, box, _lines = seed(db)
    rows = materials(db)
    scope = frozenset({account})
    svc = WarehouseService(db)
    row = svc.detail(order.id, scope)
    carton, bag = rows[("carton", "42×32×35")], rows[("bag", "25×35")]
    svc.command(
        order.id,
        "rebox",
        rebox(
            account,
            row,
            [
                dict(
                    packaging_mode="replaced",
                    carton_material_id=str(carton.id),
                    bag_material_id=str(bag.id),
                    bags_per_box=5,
                    boxes=2,
                    units_per_box=5,
                    gross_weight_kg=3,
                )
            ],
        ),
        "fixture",
        scope,
    )
    box = db.get(PackingBoxSet, row.box_set.id)
    box.completed_at = datetime(2026, 11, 10, 4, 0, tzinfo=UTC)
    # materials() 的单价从今天起生效；装箱完成日在 11 月，再补一条 11-01 起生效的测试单价
    for material in (carton, bag):
        db.add(
            PackingMaterialPrice(
                material_id=material.id,
                unit_price=TEST_CARTON_PRICE if material is carton else TEST_BAG_PRICE,
                effective_from=datetime(2026, 11, 1).date(),
                created_by="fixture",
            )
        )
    db.add(PackingLaborRate(month="2026-11", unit_price=Decimal("0.60"), created_by="fixture"))
    db.flush()
    db.commit()  # savepoint only
    return account, order, scope, rows


def test_print_logs_count_and_show_on_the_order(fee_db):  # noqa: F811
    db = fee_db
    account, order, _box, _ = seed(db)
    scope = frozenset({account})
    first = record_prints(db, [order.id], "fixture", scope)
    second = record_prints(db, [order.id, order.id], "fixture", scope)
    assert first.items[0].print_count == 1 and second.items[0].print_count == 2
    row = WarehouseService(db).detail(order.id, scope)
    assert row.print_count == 2 and row.last_printed_by == "fixture"
    assert row.version == 1  # printing does not touch the order
    with pytest.raises(ApiError):
        record_prints(db, [order.id], "fixture", frozenset({"other-account"}))


def test_custom_material_has_no_price_and_records_source_and_user(fee_db):  # noqa: F811
    db = fee_db
    account, order, _box, _ = seed(db)
    materials(db)
    svc = PackingMaterialService(db)
    body = MaterialCustomCreate(
        kind="bag", length_cm=Decimal(33), width_cm=Decimal(21), order_id=order.id
    )
    ident, created = svc.create_custom(body, "fixture", frozenset({account}))
    again, created_again = svc.create_custom(
        MaterialCustomCreate(
            kind="bag", length_cm=Decimal(21), width_cm=Decimal(33), order_id=order.id
        ),
        "fixture",
        frozenset({account}),
    )
    assert created and not created_again and again == ident
    new = next(m for m in svc.read(False, True).materials if m.id == ident)
    assert new.spec == "21×33" and new.current_price is None and new.price_missing
    assert new.source == "warehouse_custom" and new.created_from_order_pk == order.pk
    seeded = next(m for m in svc.read(False).materials if m.spec == "25×35")
    assert seeded.source == "catalog" and not seeded.price_missing
    existing, created_existing = svc.create_custom(
        MaterialCustomCreate(
            kind="bag", length_cm=Decimal(35), width_cm=Decimal(25), order_id=order.id
        ),
        "fixture",
        frozenset({account}),
    )
    assert existing == seeded.id and not created_existing
    # 未设单价提醒：只列一条单价都没有的启用耗材
    reminder = unpriced_materials(db)
    assert [i.id for i in reminder.items] == [ident] and reminder.items[0].days_waiting >= 0
    assert reminder.items[0].created_from_order_pk == order.pk
    # 单价选填：填了当天起生效，不进提醒
    priced, _ = svc.create_custom(
        MaterialCustomCreate(
            kind="bag",
            length_cm=Decimal(40),
            width_cm=Decimal(50),
            order_id=order.id,
            unit_price=Decimal("0.12"),
        ),
        "fixture",
        frozenset({account}),
    )
    with_price = next(m for m in svc.read(False).materials if m.id == priced)
    assert with_price.current_price == Decimal("0.1200") and not with_price.price_missing
    assert [i.id for i in unpriced_materials(db).items] == [ident]


def test_price_filled_later_reprices_open_orders(fee_db):  # noqa: F811
    db = fee_db
    account, order, scope, _rows = _priced_order(db)
    svc = PackingMaterialService(db)
    ident, _ = svc.create_custom(
        MaterialCustomCreate(
            kind="carton",
            length_cm=Decimal(47),
            width_cm=Decimal(24),
            height_cm=Decimal(20),
            order_id=order.id,
        ),
        "fixture",
        scope,
    )
    row = WarehouseService(db).detail(order.id, scope)
    WarehouseService(db).command(
        order.id,
        "rebox",
        rebox(
            account,
            row,
            [
                dict(
                    packaging_mode="replaced",
                    carton_material_id=str(ident),
                    bag_material_id=None,
                    bags_per_box=0,
                    boxes=2,
                    units_per_box=5,
                    gross_weight_kg=3,
                )
            ],
        ),
        "fixture",
        scope,
    )
    fee = WarehouseService(db).detail(order.id, scope).packing_fee
    assert fee.total is None and fee.missing_materials == ["47×24×20"]
    from app.modules.pmc_domestic.packing_fee import PackingPrices

    before = PackingPrices(db)
    svc.add_price(
        ident,
        MaterialPriceCreate(unit_price=Decimal("3.2"), effective_from=datetime(2026, 11, 1).date()),
        "fixture",
    )
    assert svc.price_effect(ident, before) == (1, 1)
    fee = WarehouseService(db).detail(order.id, scope).packing_fee
    assert fee.material_fee == Decimal("6.4000") and fee.total is not None


def test_fee_review_edit_approve_freeze(fee_db):  # noqa: F811
    db = fee_db
    _account, order, scope, _rows = _priced_order(db)
    svc = PackingFeeReviewService(db)
    listed = svc.list(FeeQuery(month="2026-11"), scope, True, True)
    row = next(r for r in listed.items if r.order_id == order.id)
    # 测试单价：(5.5 + 0.125 × 5) × 2 = 12.25; 10 件 × 0.60 = 6.00
    assert row.system.material_fee == Decimal("12.25") and row.system.labor_fee == Decimal("6.00")
    assert row.system.total == Decimal("18.25") and row.state == "pending" and row.can_approve
    assert [line.carton_spec for line in row.lines] == ["42×32×35"]

    edited = svc.edit(
        order.id,
        FeeEditCommand(
            box_set_version=row.box_set_version,
            adjusted_material_fee=Decimal("10.00"),
            reason="纸箱实际按 10 元结",
        ),
        "fixture",
        scope,
    )
    assert edited.adjusted and edited.reviewed.total == Decimal("16.00")
    assert edited.system.total == Decimal("18.25")  # system amount is kept
    with pytest.raises(ApiError) as same:
        svc.edit(
            order.id,
            FeeEditCommand(
                box_set_version=row.box_set_version,
                adjusted_material_fee=Decimal("10.00"),
                reason="再保存一次",
            ),
            "fixture",
            scope,
        )
    assert same.value.details["reason"] == "NO_CHANGE"

    result = svc.approve(
        FeeApproveCommand(items=[{"order_id": order.id, "box_set_version": row.box_set_version}]),
        "fixture",
        scope,
    )
    assert result.approved == [order.id]
    db.add(PackingLaborRate(month="2026-11", unit_price=Decimal("0.70"), created_by="fixture"))
    db.flush()
    frozen = svc.row(order.id, scope)
    assert frozen.frozen and frozen.state == "approved"
    assert frozen.reviewed.total == Decimal("16.00")  # later price changes do not move it
    warehouse = WarehouseService(db).detail(order.id, scope).packing_fee
    assert warehouse.review_state == "approved" and warehouse.total == Decimal("16.00")
    with pytest.raises(ApiError) as locked:
        svc.edit(
            order.id,
            FeeEditCommand(box_set_version=row.box_set_version, note="x", reason="改备注"),
            "fixture",
            scope,
        )
    assert locked.value.details["reason"] == "FEE_ALREADY_APPROVED"

    # 「退回」已取消：0110 之前（5173 本地版本）留下的 returned 记录按待审核显示
    review = db.get(PackingFeeReview, order.id)
    review.state, review.snapshot, review.reviewed_by, review.reviewed_at = (
        "returned",
        None,
        None,
        None,
    )
    db.flush()
    legacy = svc.row(order.id, scope)
    assert legacy.state == "pending" and not legacy.frozen
    assert legacy.system.labor_fee == Decimal("7.00")  # live again
    actions = [e.action for e in svc.events(order.id, scope).items]
    assert actions == ["approve", "edit"]


def test_rebox_before_approval_reprices_and_after_approval_is_locked(fee_db):  # noqa: F811
    db = fee_db
    account, order, scope, rows = _priced_order(db)
    svc = PackingFeeReviewService(db)
    row = svc.row(order.id, scope)
    svc.edit(
        order.id,
        FeeEditCommand(
            box_set_version=row.box_set_version,
            adjusted_material_fee=Decimal("10.00"),
            reason="先按 10 元",
        ),
        "fixture",
        scope,
    )
    original = [
        dict(
            packaging_mode="original",
            bag_material_id=None,
            bags_per_box=0,
            boxes=1,
            units_per_box=10,
            gross_weight_kg=3,
            length_cm=58,
            width_cm=40,
            height_cm=45,
        )
    ]
    warehouse = WarehouseService(db)
    warehouse.command(
        order.id,
        "rebox",
        rebox(account, warehouse.detail(order.id, scope), original),
        "fixture",
        scope,
    )
    after = svc.row(order.id, scope)
    assert after.state == "pending" and after.stale and not after.adjusted
    assert after.system.material_fee == Decimal("0.00")  # 原箱不收纸箱费，按新装箱重算
    svc.approve(
        FeeApproveCommand(items=[{"order_id": order.id, "box_set_version": after.box_set_version}]),
        "fixture",
        scope,
    )
    with pytest.raises(ApiError) as locked:
        warehouse.command(
            order.id,
            "rebox",
            rebox(account, warehouse.detail(order.id, scope), original),
            "fixture",
            scope,
        )
    assert locked.value.details["reason"] == "FEE_APPROVED_LOCKED"


def test_estimated_labor_rate_blocks_approval_until_amount_is_set(fee_db):  # noqa: F811
    db = fee_db
    _account, order, scope, _rows = _priced_order(db)
    db.query(PackingLaborRate).filter(PackingLaborRate.month == "2026-11").delete()
    db.add(PackingLaborRate(month="2026-09", unit_price=Decimal("0.50"), created_by="fixture"))
    db.flush()
    svc = PackingFeeReviewService(db)
    row = svc.row(order.id, scope)
    assert row.labor_estimated and row.approve_blocked == ["LABOR_RATE_ESTIMATED"]
    result = svc.approve(
        FeeApproveCommand(items=[{"order_id": order.id, "box_set_version": row.box_set_version}]),
        "fixture",
        scope,
    )
    assert result.approved == [] and result.skipped[0]["reason"] == "LABOR_RATE_ESTIMATED"
    svc.edit(
        order.id,
        FeeEditCommand(
            box_set_version=row.box_set_version,
            adjusted_labor_fee=Decimal("5.00"),
            reason="按 9 月单价先结",
        ),
        "fixture",
        scope,
    )
    assert svc.row(order.id, scope).can_approve


def test_new_routes_need_their_own_permissions(fee_db):  # noqa: F811
    db = fee_db
    account, order, _scope, _rows = _priced_order(db)
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    from app.modules.integration_sync.dependencies import require_source_account_scope

    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({account})
    actor = {"value": Principal(user_id="viewer", permissions=frozenset({VIEW}))}
    app.dependency_overrides[get_optional_principal] = lambda: actor["value"]
    prefix = "/api/pmc/domestic/packing-warehouse"
    custom = {"kind": "bag", "length_cm": "60", "width_cm": "45", "order_id": str(order.id)}
    with TestClient(app) as client:
        printed = client.post(prefix + "/print-logs", json={"order_ids": [str(order.id)]})
        assert printed.status_code == 200 and printed.json()["data"]["items"][0]["print_count"] == 1
        assert client.get(prefix + "/fees?month=2026-11").status_code == 403
        assert client.post(prefix + "/materials/custom", json=custom).status_code == 403
        assert client.get(prefix + "/materials").json()["data"]["can_create_custom"] is False
        assert client.get(prefix + "/materials/unpriced").json()["data"]["total"] == 0  # 非维护人
        assert client.post(prefix + f"/fees/{order.id}/return", json={}).status_code == 404
        actor["value"] = Principal(
            user_id="clerk", permissions=frozenset({VIEW, CUSTOM_PERMISSION, VIEW_PERMISSION})
        )
        made = client.post(prefix + "/materials/custom", json=custom)
        assert made.status_code == 200 and made.json()["data"]["created"] is True
        fees = client.get(prefix + "/fees?month=2026-11").json()["data"]
        assert fees["can_edit"] is False and fees["can_review"] is False
        item = next(i for i in fees["items"] if i["order_id"] == str(order.id))
        body = {"items": [{"order_id": item["order_id"], "box_set_version": 2}]}
        assert client.post(prefix + "/fees/approve", json=body).status_code == 403
        actor["value"] = Principal(
            user_id="checker", permissions=frozenset({VIEW, VIEW_PERMISSION, REVIEW_PERMISSION})
        )
        body["items"][0]["box_set_version"] = item["box_set_version"]
        approved = client.post(prefix + "/fees/approve", json=body)
        assert approved.status_code == 200 and approved.json()["data"]["approved"] == [
            item["order_id"]
        ]
