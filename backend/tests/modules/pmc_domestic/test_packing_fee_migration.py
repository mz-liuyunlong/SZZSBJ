"""Migration 0107 matches the ORM (tables, constraints, indexes). PostgreSQL opt-in only.

The guarded local dev database must already be at 0107 (``public`` holds the migrated
schema); the ORM side is created in a throwaway schema and both are compared with
``table_structure``. Same opt-in as the other packing tests: PACKING_LOCAL_INTEGRATION=1.
"""

import os
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.db.base import Base
from app.db.model_registry import register_productlist_sync_models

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


def test_migration_0107_matches_orm():
    if os.environ.get("PACKING_LOCAL_INTEGRATION") != "1":
        pytest.skip("explicit local integration opt-in required")
    url = make_url(os.environ["DATABASE_URL"])
    assert url.host == "127.0.0.1" and url.port == 55432 and url.database == "szzsbj_dev"
    register_productlist_sync_models()
    orm = f"fee_orm0107_{uuid4().hex[:12]}"
    admin = create_engine(url, hide_parameters=True)
    try:
        with admin.begin() as c:
            assert c.scalar(text("select current_database()")) == "szzsbj_dev"
            if (
                c.scalar(text("select to_regclass('public.ops_domestic_packing_materials')"))
                is None
            ):
                pytest.skip("database is not at migration 0107")
            c.execute(text(f'CREATE SCHEMA "{orm}"'))
        with admin.begin() as c:
            c.execute(text(f'SET LOCAL search_path TO "{orm}"'))
            # Only the box-line FK target is needed from outside this migration.
            c.execute(
                text(
                    "CREATE TABLE ops_domestic_packing_box_sets "
                    "(LIKE public.ops_domestic_packing_box_sets INCLUDING ALL)"
                )
            )
            Base.metadata.create_all(c, tables=[Base.metadata.tables[n] for n in (*NEW, LINES)])
        with admin.connect() as c:
            assert table_structure(c, "public", (*NEW, LINES)) == table_structure(
                c, orm, (*NEW, LINES)
            )
    finally:
        with admin.begin() as c:
            assert orm.startswith("fee_orm0107_")
            c.execute(text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))
        admin.dispose()
