"""Migration 0107 on a disposable PostgreSQL database: matches the ORM and refuses a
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
from tests.db.test_domestic_chain_postgresql import _alembic, _version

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


BEFORE = "20261201_0106_walmart_sem_ads"
REVISION = "20261204_0107_domestic_packing_materials"
HEAD = "20261204_0108_domestic_bags_per_box_limit"


@pytest.fixture
def migrated():
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "packing_0107")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        yield url, database
    finally:
        drop_database(url, database)


def test_migration_0107_matches_orm(migrated):
    url, database = migrated
    # The ORM describes head: 0108 widens the bags_per_box check that 0107 creates.
    upgraded = _alembic(url, database, HEAD)
    assert upgraded.returncode == 0, upgraded.stderr
    register_productlist_sync_models()
    orm = f"fee_orm0107_{uuid4().hex[:12]}"
    engine = create_engine(url.set(database=database), hide_parameters=True)
    try:
        with engine.begin() as c:
            assert c.scalar(text("select count(*) from ops_domestic_packing_materials")) == 33
            assert c.scalar(text("select count(*) from ops_domestic_packing_material_prices")) == 0
            assert c.scalar(text("select count(*) from ops_domestic_packing_labor_rates")) == 0
            c.execute(text(f'CREATE SCHEMA "{orm}"'))
        with engine.begin() as c:
            c.execute(text(f'SET LOCAL search_path TO "{orm}"'))
            # Only the box-line FK target is needed from outside this migration.
            c.execute(
                text(
                    "CREATE TABLE ops_domestic_packing_box_sets "
                    "(LIKE public.ops_domestic_packing_box_sets INCLUDING ALL)"
                )
            )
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


def test_downgrade_of_untouched_0107_succeeds(migrated):
    url, database = migrated
    downgraded = _alembic(url, database, BEFORE, command="downgrade")
    assert downgraded.returncode == 0, downgraded.stderr
    assert _version(url, database) == [BEFORE]
