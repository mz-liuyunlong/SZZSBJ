"""Migration 0108 on a disposable PostgreSQL database: matches the ORM and refuses a
downgrade that would lose data entered after release (prices, monthly packing prices,
page-maintained materials, new-format box lines).

Runs on the dedicated domestic_chain_ci cluster only (opt-in DOMESTIC_CHAIN_DB_TESTS=1; the CI
"Domestic chain" job), never on the dev or production database.
"""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, text

from app.db.base import Base
from app.db.model_registry import register_productlist_sync_models
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import (
    _alembic,
    _version,
    project_legacy_allocation_balance,
)

NEW = (
    "ops_domestic_packing_materials",
    "ops_domestic_packing_material_prices",
    "ops_domestic_packing_labor_rates",
)
LINES = "ops_domestic_packing_box_lines"


def table_structure(conn, schema: str, tables) -> dict:
    """Columns (type, nullability), PK / unique / FK (with ON DELETE) / check names and
    definitions, and indexes (with partial predicate) of ``tables`` in ``schema``."""
    inspector = sa.inspect(conn)
    out = {}
    for name in sorted(tables):
        pk = inspector.get_pk_constraint(name, schema=schema)
        out[name] = {
            "columns": {
                c["name"]: (str(c["type"]), bool(c["nullable"]))
                for c in inspector.get_columns(name, schema=schema)
            },
            "pk": (pk["name"], tuple(pk["constrained_columns"])),
            "unique": sorted(
                (u["name"], tuple(u["column_names"]))
                for u in inspector.get_unique_constraints(name, schema=schema)
            ),
            "fk": sorted(
                (
                    f["name"],
                    tuple(f["constrained_columns"]),
                    f["referred_table"],
                    (f.get("options") or {}).get("ondelete"),
                )
                for f in inspector.get_foreign_keys(name, schema=schema)
            ),
            "check": sorted(
                (k["name"], k["sqltext"])
                for k in inspector.get_check_constraints(name, schema=schema)
            ),
            "indexes": sorted(
                (
                    i["name"],
                    tuple(i["column_names"]),
                    bool(i["unique"]),
                    str((i.get("dialect_options") or {}).get("postgresql_where")),
                )
                for i in inspector.get_indexes(name, schema=schema)
            ),
        }
    return out


BEFORE = "20261203_0107_np_performance_remarks"
REVISION = "20261204_0108_domestic_packing_materials"
HEAD = "head"  # 0109 widens the bags_per_box check; 0110 adds source / created_from_order_id


@pytest.fixture
def migrated():
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "packing_0108")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        yield url, database
    finally:
        drop_database(url, database)


def test_migration_0108_matches_orm(migrated):
    url, database = migrated
    # The ORM describes head, so the later migrations that touch these tables run first.
    upgraded = _alembic(url, database, HEAD)
    assert upgraded.returncode == 0, upgraded.stderr
    register_productlist_sync_models()
    orm = f"fee_orm0108_{uuid4().hex[:12]}"
    engine = create_engine(url.set(database=database), hide_parameters=True)
    try:
        with engine.begin() as c:
            assert c.scalar(text("select count(*) from ops_domestic_packing_materials")) == 33
            assert c.scalar(text("select count(*) from ops_domestic_packing_material_prices")) == 0
            assert c.scalar(text("select count(*) from ops_domestic_packing_labor_rates")) == 0
            c.execute(text(f'CREATE SCHEMA "{orm}"'))
        with engine.begin() as c:
            c.execute(text(f'SET LOCAL search_path TO "{orm}"'))
            # Only the FK targets are needed from outside this migration: box sets for the
            # box lines, orders for 耗材「来自哪张打包单」(0110).
            for name in ("ops_domestic_packing_box_sets", "ops_domestic_packing_orders"):
                c.execute(text(f"CREATE TABLE {name} (LIKE public.{name} INCLUDING ALL)"))
            Base.metadata.create_all(c, tables=[Base.metadata.tables[n] for n in (*NEW, LINES)])
        with engine.connect() as c:
            assert table_structure(c, "public", (*NEW, LINES)) == table_structure(
                c, orm, (*NEW, LINES)
            )
    finally:
        engine.dispose()


ENTERED = {
    "price": (
        "INSERT INTO ops_domestic_packing_material_prices (id, material_id, unit_price,"
        " effective_from, created_by, created_at) SELECT gen_random_uuid(), id, 1, current_date,"
        " 'fixture', now() FROM ops_domestic_packing_materials LIMIT 1"
    ),
    "labor": (
        "INSERT INTO ops_domestic_packing_labor_rates (id, month, unit_price, created_by,"
        " created_at) VALUES (gen_random_uuid(), '2026-12', 1, 'fixture', now())"
    ),
    "material": (
        "UPDATE ops_domestic_packing_materials SET is_active = false, updated_by = 'fixture'"
        " WHERE id = (SELECT id FROM ops_domestic_packing_materials LIMIT 1)"
    ),
}


@pytest.mark.parametrize("kind", sorted(ENTERED))
def test_downgrade_refuses_when_data_was_entered(migrated, kind):
    url, database = migrated
    engine = create_engine(url.set(database=database), hide_parameters=True)
    try:
        with engine.begin() as c:
            c.execute(text(ENTERED[kind]))
    finally:
        engine.dispose()
    refused = _alembic(url, database, BEFORE, command="downgrade")
    assert refused.returncode != 0
    assert "refusing to drop" in refused.stderr, refused.stderr
    assert _version(url, database) == [REVISION]


def test_downgrade_refuses_when_boxes_use_materials(monkeypatch):
    """#390 复审 P2：仓库已用新装箱（选了清单纸箱）保存箱行后，回滚 0108 必须拒绝（真实隔离库）。"""
    from sqlalchemy.orm import Session

    from app.modules.pmc_domestic import packing_service
    from app.modules.pmc_domestic.warehouse_models import PackingMaterial
    from app.modules.pmc_domestic.warehouse_service import WarehouseService
    from tests.modules.pmc_domestic.test_packing_fee import rebox, seed

    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "packing_0108_boxes")
    try:
        # Test the packing guard before 0156, which independently forbids downgrades.
        upgraded = _alembic(url, database, "20261225_0148_permissions_only")
        assert upgraded.returncode == 0, upgraded.stderr
        head = _version(url, database)
        monkeypatch.setattr(packing_service, "database_write_allowed", lambda env, url: True)
        engine = create_engine(url.set(database=database), hide_parameters=True)
        try:
            with Session(engine) as db:
                account, order, _box, _lines = seed(db)
                project_legacy_allocation_balance(db)
                scope = frozenset({account})
                carton = db.scalar(
                    sa.select(PackingMaterial).where(
                        PackingMaterial.kind == "carton", PackingMaterial.spec == "42×32×35"
                    )
                )
                svc = WarehouseService(db)
                row = svc.detail(order.id, scope)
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
                                bag_material_id=None,
                                bags_per_box=0,
                                boxes=1,
                                units_per_box=10,
                                gross_weight_kg=3,
                            )
                        ],
                    ),
                    "fixture",
                    scope,
                )
                db.commit()
            with engine.connect() as c:
                packed = c.scalar(
                    text(
                        "select count(*) from ops_domestic_packing_box_lines"
                        " where carton_material_id is not null"
                    )
                )
                assert packed == 1
        finally:
            engine.dispose()
        refused = _alembic(url, database, BEFORE, command="downgrade")
        assert refused.returncode != 0
        assert "boxes with packing materials; refusing to drop" in refused.stderr, refused.stderr
        assert _version(url, database) == head  # nothing was rolled back, nothing was dropped
        engine = create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as c:
                still = c.scalar(
                    text(
                        "select count(*) from ops_domestic_packing_box_lines"
                        " where carton_material_id is not null"
                    )
                )
                assert still == 1
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)


def test_downgrade_of_untouched_0108_succeeds(migrated):
    url, database = migrated
    downgraded = _alembic(url, database, BEFORE, command="downgrade")
    assert downgraded.returncode == 0, downgraded.stderr
    assert _version(url, database) == [BEFORE]
