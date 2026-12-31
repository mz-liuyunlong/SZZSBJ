"""仓库打包费（方案 2026-11-04）：费用计算、箱行包材校验、耗材清单维护。

Unit tests run everywhere; the database tests reuse the WFS throwaway-schema fixtures and
run on a disposable PostgreSQL database migrated to head (the dedicated domestic_chain_ci
cluster, opt-in DOMESTIC_CHAIN_DB_TESTS=1; the CI "Domestic chain" job runs them, never the dev
or production database). All prices here are synthetic: the migration seeds specs only
(Rocky 2026-12-03: 带价格的数据不能进 GitHub).
"""

import importlib.util
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.pmc_domestic import packing_service
from app.modules.pmc_domestic.inbound_models import DomesticBoardPublication, DomesticInboundBoard
from app.modules.pmc_domestic.packing_fee import (
    MANAGE_PERMISSION,
    PackingMaterialService,
    PackingPrices,
    material_spec,
)
from app.modules.pmc_domestic.packing_models import PackingAllocation, PackingOrder, now
from app.modules.pmc_domestic.warehouse_models import (
    PackingBoxLine,
    PackingBoxSet,
    PackingLaborRate,
    PackingMaterial,
    PackingMaterialPrice,
)
from app.modules.pmc_domestic.warehouse_schemas import (
    BoxesCommand,
    BoxLineInput,
    DoneCommand,
    LaborRateCreate,
    MaterialActiveUpdate,
    MaterialCreate,
    MaterialPriceCreate,
    ReboxCommand,
)
from app.modules.pmc_domestic.warehouse_service import WarehouseService
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic

MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / ("20261204_0108_domestic_packing_materials.py")
)


def _migration():
    spec = importlib.util.spec_from_file_location("migration_0108_under_test", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VIEW = "page:pmc:domestic-warehouse-board:view"
NOV = datetime(2026, 11, 10, 4, 0, tzinfo=UTC)  # 2026-11-10 12:00 Asia/Shanghai


def prices(materials=(), labor=()):
    """PackingPrices without a database: materials = (id, price, effective_from)."""
    p = PackingPrices.__new__(PackingPrices)
    p.materials = {}
    p.prices = {}
    for ident, price, effective in materials:
        p.prices.setdefault(ident, []).append(
            SimpleNamespace(unit_price=Decimal(price), effective_from=effective)
        )
    p.labor = {m: SimpleNamespace(unit_price=Decimal(v)) for m, v in labor}
    return p


def line(mode, boxes, per, carton=None, bag=None, bags=0):
    return SimpleNamespace(
        packaging_mode=mode,
        boxes=boxes,
        units_per_box=per,
        carton_material_id=carton,
        bag_material_id=bag,
        bags_per_box=bags,
    )


def test_worked_example_with_synthetic_prices():
    bag, carton = uuid4(), uuid4()
    p = prices(
        [(bag, "0.125", date(2026, 10, 1)), (carton, "5.5", date(2026, 10, 1))],
        [("2026-11", "0.625")],
    )
    fee = p.fee(
        [line("original", 3, 20, bag=bag, bags=2), line("replaced", 2, 30, carton=carton)], NOV
    )
    # 包材：快递袋 0.125 × 2 袋 × 3 箱 = 0.75；纸箱 5.5 × 2 箱 = 11；人工：0.625 × 120 件 = 75
    assert fee.material_fee == Decimal("11.7500")
    assert fee.labor_fee == Decimal("75.0000")
    assert fee.total == Decimal("86.75")
    assert fee.packed_units == 120 and fee.final and not fee.labor_estimated


def test_month_without_rate_reuses_latest_earlier_month_as_estimate():
    p = prices(labor=[("2026-09", "0.5"), ("2026-12", "0.9")])
    fee = p.fee([line("original", 1, 10)], NOV)
    assert fee.labor_estimated and fee.labor_rate_month == "2026-09"
    assert fee.total == Decimal("5.00")
    assert prices().fee([line("original", 1, 10)], NOV).missing == ["LABOR_RATE_MISSING"]


def test_price_in_effect_on_completion_day_and_missing_price():
    carton = uuid4()
    p = prices(
        [(carton, "5", date(2026, 10, 1)), (carton, "6", date(2026, 11, 11))],
        [("2026-11", "0")],
    )
    assert p.fee([line("replaced", 1, 1, carton=carton)], NOV).total == Decimal("5.00")
    later = datetime(2026, 11, 11, 0, 0, tzinfo=UTC)
    assert p.fee([line("replaced", 1, 1, carton=carton)], later).total == Decimal("6.00")
    early = datetime(2026, 9, 1, tzinfo=UTC)
    fee = prices([(carton, "5", date(2026, 10, 1))], [("2026-09", "1")]).fee(
        [line("replaced", 1, 1, carton=carton)], early
    )
    assert fee.total is None and fee.missing == ["MATERIAL_PRICE_MISSING"]


def test_boxes_saved_before_materials_list_are_not_charged():
    fee = prices(labor=[("2026-11", "0.5")]).fee([line(None, 2, 10)], NOV)
    assert fee.total is None and fee.material_fee is None and fee.labor_fee is None
    assert fee.missing == ["LEGACY_BOXES"] and fee.packed_units == 20


def test_open_order_is_priced_today_and_not_final():
    fee = prices(labor=[("2000-01", "1")]).fee([line("original", 1, 1)], None)
    assert not fee.final and fee.labor_estimated


def test_spec_normalises_bag_sides_and_numbers():
    assert material_spec("bag", 35, 25)[0] == "25×35"
    assert material_spec("bag", Decimal("42.0"), 55)[0] == "42×55"
    assert material_spec("carton", Decimal("33.50"), 27, 21)[0] == "33.5×27×21"


def test_box_line_contract():
    ok = dict(boxes=1, units_per_box=1, gross_weight_kg=Decimal(1))
    dims = dict(length_cm=Decimal(10), width_cm=Decimal(10), height_cm=Decimal(10))
    assert BoxLineInput(packaging_mode="original", **ok, **dims).box_type == "custom"
    assert BoxLineInput(packaging_mode="replaced", carton_material_id=uuid4(), **ok).box_type == (
        "carton"
    )
    bad = [
        dict(packaging_mode="replaced", **ok),  # no carton
        dict(packaging_mode="original", **ok),  # no sizes
        dict(packaging_mode="original", carton_material_id=uuid4(), **ok, **dims),
        dict(packaging_mode="original", bag_material_id=uuid4(), **ok, **dims),  # 0 bags
        dict(packaging_mode="original", bags_per_box=2, **ok, **dims),  # bags without bag
        # one unit per bag: with a bag, bags per box must equal units per box
        dict(packaging_mode="original", bag_material_id=uuid4(), bags_per_box=2, **ok, **dims),
        dict(box_type="A", **ok),  # A/B/C are no longer accepted
    ]
    for values in bad:
        with pytest.raises(ValidationError):
            BoxLineInput(**values)
    big = dict(boxes=1, units_per_box=500, gross_weight_kg=Decimal(1), **dims)
    bag = uuid4()
    bagged = BoxLineInput(packaging_mode="original", bag_material_id=bag, bags_per_box=500, **big)
    assert bagged.bags_per_box == 500  # above the old 100 cap


# ---- database ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def fee_engine():
    """One disposable database at alembic head for this module; dropped afterwards."""
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "packing_fee")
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
def fee_db(fee_engine, monkeypatch):
    # The write guard only knows the local dev / test databases; this one is a disposable
    # database on the CI cluster, created and dropped by this module.
    monkeypatch.setattr(packing_service, "database_write_allowed", lambda env, url: True)
    with fee_engine.connect() as conn:
        outer = conn.begin()
        session = Session(
            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        try:
            yield session
        finally:
            session.close()
            outer.rollback()


# Synthetic prices, effective today so they win over anything already in the local DB.
TEST_CARTON_PRICE = Decimal("5.5")
TEST_BAG_PRICE = Decimal("0.125")
TEST_LABOR_PRICE = Decimal("0.625")


def seed(s):
    """One approved packing order with a completed 原箱 box set (two lines, 4 + 6 pcs)."""
    account = "packing-fee-fixture-" + uuid4().hex
    pub = DomesticBoardPublication(
        id=uuid4(),
        source_account_ref=account,
        source_warehouse_id="16168",
        status="published",
        is_current=True,
        batch_run_id=uuid4(),
        statement_run_ids=[],
        coverage_start=date(2026, 10, 1),
        coverage_end=date(2026, 10, 23),
        source_observed_at=now(),
        builder_version="fixture",
        quality_report={},
    )
    s.add(pub)
    s.flush()
    board = DomesticInboundBoard(
        id=uuid4(),
        publication_id=pub.id,
        source_account_ref=account,
        source_warehouse_id="16168",
        inbound_order_sn="IB-FEE-TEST",
        sku="TEST-SKU",
        store_id="fixture-store",
        attribution_key="fixture-store",
        balance_num=100,
        arrival_business_date=date(2026, 10, 20),
        payload_json={"available_good_num": 100},
    )
    s.add(board)
    s.flush()
    oid = uuid4()
    snapshot = dict(
        id=str(oid),
        candidate_version="a" * 64,
        source_account_ref=account,
        warehouse_id="16168",
        publication_id=str(pub.id),
        board_id=str(board.id),
        inbound_order_sn=board.inbound_order_sn,
        sku=board.sku,
        product_name="测试商品",
        store_id="fixture-store",
        store_name="测试店",
        item_id="123456",
        gtin="00000000000001",
        msku="TEST-MSKU",
        purchase_order_sns=[],
        arrival_purchased=None,
        candidate_created_on="2026-10-20",
        overdue=False,
        stock_balance=100,
        available_quantity=100,
        default_quantity=10,
        can_approve=True,
        blocked_reasons=[],
        source_observed_at=now().isoformat(),
    )
    order = PackingOrder(
        id=oid,
        source_account_ref=account,
        warehouse_id="16168",
        candidate_id=oid,
        inbound_order_sn=board.inbound_order_sn,
        sku=board.sku,
        store_id="fixture-store",
        item_id="123456",
        pk="PK-" + oid.hex[:20],
        qty=10,
        customs_value=False,
        customs_src="default",
        is_test=True,
        business_test=True,
        status="approved",
        version=1,
        source_publication_id=pub.id,
        source_board_id=board.id,
        snapshot_json=snapshot,
        actor_uid="fixture",
    )
    s.add(order)
    s.flush()
    # This fixture also seeds pre-0171 databases without reconciled_qty.
    s.execute(
        PackingAllocation.__table__.insert().values(
            order_id=oid,
            source_account_ref=account,
            warehouse_id="16168",
            source_board_id=board.id,
            source_publication_id=pub.id,
            qty=10,
        )
    )
    box = PackingBoxSet(
        id=uuid4(),
        order_id=oid,
        total_qty=10,
        approved_qty_snapshot=10,
        version=1,
        completed_at=now(),
        completed_by="fixture",
        actor_uid="fixture",
    )
    s.add(box)
    s.flush()
    lines = []
    for n, per in enumerate((4, 6), 1):
        box_line = PackingBoxLine(
            id=uuid4(),
            box_set_id=box.id,
            line_no=n,
            box_type="custom",
            packaging_mode="original",
            bags_per_box=0,
            boxes=1,
            units_per_box=per,
            length_cm=58,
            width_cm=40,
            height_cm=45,
            gross_weight_kg=3,
        )
        s.add(box_line)
        lines.append(box_line)
    s.flush()
    s.commit()  # Commit only the fixture savepoint; the outer test transaction still rolls back.
    return account, order, box, lines


def materials(db):
    """0108 spec catalog + synthetic prices effective today (the migration seeds none)."""
    m = _migration()
    existing = {(r.kind, r.spec): r for r in db.scalars(select(PackingMaterial)).all()}
    rows = [("carton", f"{ln}×{wd}×{ht}", ln, wd, ht) for ln, wd, ht in m.CARTONS]
    rows += [("bag", f"{short}×{ln}", ln, short, None) for short, ln in m.BAGS]
    today = datetime.now(UTC).date()
    for kind, spec, length, width, height in rows:
        row = existing.get((kind, spec))
        if row is None:
            row = PackingMaterial(
                kind=kind,
                spec=spec,
                length_cm=Decimal(length),
                width_cm=Decimal(width),
                height_cm=Decimal(height) if height else None,
                created_by="fixture",
                updated_by="fixture",
            )
            db.add(row)
            db.flush()
        db.add(
            PackingMaterialPrice(
                material_id=row.id,
                unit_price=TEST_CARTON_PRICE if kind == "carton" else TEST_BAG_PRICE,
                effective_from=today,
                created_by="fixture",
            )
        )
    month = today.strftime("%Y-%m")
    if db.scalar(select(PackingLaborRate.id).where(PackingLaborRate.month == month)) is None:
        db.add(PackingLaborRate(month=month, unit_price=TEST_LABOR_PRICE, created_by="fixture"))
    db.flush()
    return {(r.kind, r.spec): r for r in db.scalars(select(PackingMaterial)).all()}


def test_seed_catalog_has_specs_only():
    m = _migration()
    assert len(m.CARTONS) == 15 and len(m.BAGS) == 18
    assert all(len(c) == 3 for c in m.CARTONS) and all(len(b) == 2 for b in m.BAGS)
    specs = [material_spec("carton", ln, wd, ht)[0] for ln, wd, ht in m.CARTONS]
    bags = [material_spec("bag", ln, short)[0] for short, ln in m.BAGS]
    assert len(set(specs)) == 15 and len(set(bags)) == 18
    assert bags == [f"{short}×{ln}" for short, ln in m.BAGS]  # stored text == normalised
    assert ("48", "38", "31.5") in m.CARTONS
    # No prices in the public repository (Rocky 2026-12-03).
    assert not hasattr(m, "LABOR_SEED") and not hasattr(m, "EFFECTIVE")
    assert m.down_revision == "20261203_0107_np_performance_remarks"  # main latest (#391)


def rebox(account, row, lines):
    return ReboxCommand(
        source_account_ref=account,
        expected_version=row.version,
        expected_box_version=row.box_set.version,
        idempotency_key=uuid4(),
        reason="换箱核算",
        lines=lines,
    )


def legacy(db, lines):
    """Turn the WFS fixture's lines back into boxes saved before 耗材清单 (no packaging data)."""
    for line in lines:
        line.box_type, line.packaging_mode, line.bags_per_box = "A", None, None
    db.flush()
    db.commit()  # savepoint only


LEGACY_REFILL = dict(
    packaging_mode="original",
    boxes=1,
    units_per_box=10,
    gross_weight_kg=3,
    length_cm=58,
    width_cm=40,
    height_cm=45,
)


def legacy_draft(db, svc, order, scope, row):
    """Reopen the fixture's completed legacy box set as a draft saved before 耗材清单."""
    box = db.get(PackingBoxSet, row.box_set.id)
    box.completed_at, box.completed_by = None, None
    db.flush()
    db.commit()  # savepoint only
    return svc.detail(order.id, scope)


def test_completed_legacy_boxes_show_no_fee_and_are_locked(fee_db):
    db = fee_db
    account, order, _box, lines = seed(db)
    materials(db)
    legacy(db, lines)
    scope = frozenset({account})
    svc = WarehouseService(db)
    row = svc.detail(order.id, scope)
    assert row.packing_fee.total is None and row.packing_fee.missing == ["LEGACY_BOXES"]
    with pytest.raises(ApiError) as error:
        svc.command(order.id, "rebox", rebox(account, row, [LEGACY_REFILL]), "fixture", scope)
    assert error.value.status_code == 409
    assert error.value.details["reason"] == "LEGACY_BOXES_LOCKED"
    db.rollback()
    after = svc.detail(order.id, scope)
    assert [line.packaging_mode for line in after.box_set.lines] == [None] * len(lines)
    assert after.box_set.version == row.box_set.version


def test_legacy_draft_refilled_in_new_format_is_charged(fee_db):
    db = fee_db
    account, order, _box, lines = seed(db)
    materials(db)
    legacy(db, lines)
    scope = frozenset({account})
    svc = WarehouseService(db)
    draft = legacy_draft(db, svc, order, scope, svc.detail(order.id, scope))
    assert draft.packing_fee.missing[0] == "LEGACY_BOXES"
    saved = svc.command(
        order.id,
        "boxes",
        BoxesCommand(
            source_account_ref=account,
            expected_version=draft.version,
            idempotency_key=uuid4(),
            lines=[LEGACY_REFILL],
        ),
        "fixture",
        scope,
    )
    assert [line.packaging_mode for line in saved.box_set.lines] == ["original"]
    fee = saved.packing_fee
    assert "LEGACY_BOXES" not in fee.missing and not fee.final
    # 原箱、无快递袋：包材费 0；人工费 = 打包单价 × 10 件（未完成，按今天预估）
    assert fee.material_fee == Decimal("0")
    assert fee.total == (fee.labor_unit_price * 10).quantize(Decimal("0.01"))


def test_legacy_draft_completed_unchanged_is_not_charged(fee_db):
    db = fee_db
    account, order, _box, lines = seed(db)
    materials(db)
    legacy(db, lines)
    scope = frozenset({account})
    svc = WarehouseService(db)
    draft = legacy_draft(db, svc, order, scope, svc.detail(order.id, scope))
    done = svc.command(
        order.id,
        "done",
        DoneCommand(
            source_account_ref=account,
            expected_version=draft.version,
            idempotency_key=uuid4(),
            expected_box_version=draft.box_set.version,
            requirement_version=draft.product_requirement.version,
            package=dict(length_cm=58, width_cm=40, height_cm=45, gross_weight_g=3000),
        ),
        "fixture",
        scope,
    )
    assert done.box_set.completed_at is not None
    assert done.packing_fee.total is None and done.packing_fee.missing == ["LEGACY_BOXES"]


def test_rebox_with_materials_is_charged(fee_db):
    db = fee_db
    account, order, box, _ = seed(db)
    scope = frozenset({account})
    svc = WarehouseService(db)
    rows = materials(db)
    row = svc.detail(order.id, scope)
    assert row.packing_fee.missing in ([], ["LABOR_RATE_MISSING"])
    carton, bag = rows[("carton", "42×32×35")], rows[("bag", "25×35")]
    changed = svc.command(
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
    saved = changed.box_set.lines[0]
    assert saved.box_type == "carton" and saved.length_cm == Decimal("42.0000")
    fee = changed.packing_fee
    # (5.5 + 0.125 × 5) × 2 = 12.25; 10 件 × rate of the completion month (or estimate)
    assert fee.material_fee == Decimal("12.2500")
    assert fee.total == (Decimal("12.25") + fee.labor_unit_price * 10).quantize(Decimal("0.01"))


def test_carton_sizes_cannot_be_overridden_and_disabled_material_cannot_be_picked(fee_db):
    db = fee_db
    account, order, _box, _ = seed(db)
    scope = frozenset({account})
    svc = WarehouseService(db)
    row = svc.detail(order.id, scope)
    carton = materials(db)[("carton", "54×40×35")]
    db.commit()  # savepoint only: keeps the catalog across the rollback below
    base = dict(
        packaging_mode="replaced",
        carton_material_id=str(carton.id),
        boxes=1,
        units_per_box=10,
        gross_weight_kg=3,
    )
    with pytest.raises(ApiError) as error:
        svc.command(
            order.id, "rebox", rebox(account, row, [{**base, "length_cm": 50}]), "fixture", scope
        )
    assert error.value.details["reason"] == "CARTON_DIMENSIONS_CHANGED"
    db.rollback()
    row = svc.detail(order.id, scope)
    changed = svc.command(order.id, "rebox", rebox(account, row, [base]), "fixture", scope)
    PackingMaterialService(db).set_active(
        carton.id, MaterialActiveUpdate(is_active=False), "fixture"
    )
    # The box already uses it: changing the same box keeps working.
    again = svc.command(order.id, "rebox", rebox(account, changed, [base]), "fixture", scope)
    other_account, other_order, _, _ = seed(db)
    other = svc.detail(other_order.id, frozenset({other_account}))
    with pytest.raises(ApiError) as error:
        svc.command(
            other_order.id,
            "rebox",
            rebox(other_account, other, [base]),
            "fixture",
            frozenset({other_account}),
        )
    assert error.value.details["reason"] == "MATERIAL_DISABLED"
    assert again.box_set.version == changed.box_set.version + 1


def test_material_list_maintenance(fee_db):
    db = fee_db
    svc = PackingMaterialService(db)
    before = len(svc.read(False).materials)
    svc.create(
        MaterialCreate(
            kind="bag",
            length_cm=Decimal(12),
            width_cm=Decimal(90),
            unit_price=Decimal("1.00"),
            effective_from=date(2026, 11, 1),
            color="白色",
        ),
        "fixture",
    )
    data = svc.read(True)
    new = next(m for m in data.materials if m.spec == "12×90")
    assert len(data.materials) == before + 1 and new.current_price == Decimal("1.0000")
    with pytest.raises(ApiError) as error:
        svc.create(
            MaterialCreate(
                kind="bag",
                length_cm=Decimal(90),
                width_cm=Decimal(12),
                unit_price=Decimal(1),
                effective_from=date(2026, 11, 1),
            ),
            "fixture",
        )
    assert error.value.details["reason"] == "MATERIAL_SPEC_EXISTS"
    svc.add_price(
        new.id,
        MaterialPriceCreate(unit_price=Decimal("2.00"), effective_from=date(2026, 11, 2)),
        "fixture",
    )
    assert next(m for m in svc.read(True).materials if m.id == new.id).current_price == Decimal(
        "2.0000"
    )
    svc.add_labor_rate(LaborRateCreate(month="2026-11", unit_price=Decimal("3.00")), "fixture")
    current = svc.read(True).labor_current
    if current.month == "2026-11":
        assert current.unit_price == Decimal("3.0000") and not current.estimated
    with pytest.raises(ValidationError):
        LaborRateCreate(month="2026-13", unit_price=Decimal(1))
    with pytest.raises(ValidationError):
        MaterialCreate(
            kind="carton",
            length_cm=Decimal(1),
            width_cm=Decimal(1),
            unit_price=Decimal(1),
            effective_from=date(2026, 11, 1),
        )


def test_materials_routes_read_for_viewers_write_only_with_manage(fee_db):
    db = fee_db
    materials(db)
    db.commit()
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    actor = {"value": Principal(user_id="viewer", permissions=frozenset({VIEW}))}
    app.dependency_overrides[get_optional_principal] = lambda: actor["value"]
    prefix = "/api/pmc/domestic/packing-warehouse"
    body = {"month": "2026-11", "unit_price": "3.00"}
    with TestClient(app) as client:
        read = client.get(prefix + "/materials")
        assert read.status_code == 200 and read.json()["data"]["can_manage"] is False
        assert len(read.json()["data"]["materials"]) >= 33
        denied = client.post(prefix + "/labor-rates", json=body)
        assert denied.status_code == 403
        actor["value"] = Principal(user_id="manager", permissions=frozenset({MANAGE_PERMISSION}))
        assert client.get(prefix + "/materials").status_code == 403  # page view still required
        actor["value"] = Principal(
            user_id="manager", permissions=frozenset({VIEW, MANAGE_PERMISSION})
        )
        saved = client.post(prefix + "/labor-rates", json=body)
        assert saved.status_code == 200 and saved.json()["data"]["can_manage"] is True
        # The fixture also holds a rate for the current month; find the one just saved.
        rates = saved.json()["data"]["labor_rates"]
        assert any(r["month"] == "2026-11" and r["created_by"] == "manager" for r in rates)


@pytest.mark.parametrize("env", ["local", "test", "production"])
def test_material_writes_follow_the_database_write_guard(env, monkeypatch):
    """#390 复审 P1：新增纸箱 / 改价 / 停用 / 填月单价和装箱一样，先过数据库写入保护。"""
    from sqlalchemy.engine import make_url

    # A URL the guard refuses in every environment (query parameters are never allowed).
    url = make_url("postgresql+psycopg://user:x@127.0.0.1:55432/szzsbj_dev?options=-c%20x=1")
    assert not packing_service.database_write_allowed(env, url)
    monkeypatch.setattr(
        packing_service, "get_settings", lambda: SimpleNamespace(app_env=SimpleNamespace(value=env))
    )
    touched = []
    session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(engine=SimpleNamespace(url=url)),
        get=lambda *a, **k: touched.append("get"),
        add=lambda *a: touched.append("add"),
        scalar=lambda *a: touched.append("scalar"),
        commit=lambda: touched.append("commit"),
    )
    svc = PackingMaterialService(session)
    ident = uuid4()
    writes = [
        lambda: svc.create(
            MaterialCreate(
                kind="bag",
                length_cm=Decimal(30),
                width_cm=Decimal(20),
                unit_price=Decimal("0.1"),
                effective_from=date(2026, 12, 1),
            ),
            "fixture",
        ),
        lambda: svc.add_price(
            ident,
            MaterialPriceCreate(unit_price=Decimal("0.2"), effective_from=date(2026, 12, 1)),
            "fixture",
        ),
        lambda: svc.set_active(ident, MaterialActiveUpdate(is_active=False), "fixture"),
        lambda: svc.add_labor_rate(
            LaborRateCreate(month="2026-12", unit_price=Decimal("0.5")), "fixture"
        ),
    ]
    for write in writes:
        with pytest.raises(ApiError) as refused:
            write()
        assert refused.value.status_code == 403
        assert refused.value.details["reason"] == "LOCAL_DATABASE_ONLY"
    assert touched == []  # refused before anything was read or written


def test_migration_0109_only_widens_the_bags_per_box_check(monkeypatch):
    path = MIGRATION.with_name("20261204_0109_domestic_bags_per_box_limit.py")
    spec = importlib.util.spec_from_file_location("migration_0109_under_test", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.down_revision == "20261204_0108_domestic_packing_materials"
    calls = []
    monkeypatch.setattr(m.op, "drop_constraint", lambda *a, **k: calls.append(("drop", a, k)))
    monkeypatch.setattr(m.op, "create_check_constraint", lambda *a: calls.append(("create", a)))
    m.upgrade()
    assert calls == [
        ("drop", ("warehouse_bags_per_box", "ops_domestic_packing_box_lines"), {"type_": "check"}),
        (
            "create",
            (
                "warehouse_bags_per_box",
                "ops_domestic_packing_box_lines",
                "bags_per_box IS NULL OR bags_per_box BETWEEN 0 AND 100000",
            ),
        ),
    ]
    stored = SimpleNamespace(scalar_one=lambda: 2)
    bind = SimpleNamespace(execute=lambda *_: stored)
    monkeypatch.setattr(m.op, "get_bind", lambda: bind)
    with pytest.raises(RuntimeError, match="more than 100"):
        m.downgrade()
