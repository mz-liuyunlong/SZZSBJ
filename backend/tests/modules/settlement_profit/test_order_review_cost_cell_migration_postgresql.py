"""迁移 0118（成本格录入、复审指纹）：与 ORM 一致、回滚保护。

一次性 PostgreSQL 库；需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa

from app.db.base import Base

# 导入即把两张表登记到 Base.metadata
from app.modules.settlement_profit import models  # noqa: F401
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee_migration import table_structure

BEFORE = "20261211_0117_woo_auto_publish"
REVISION = "20261211_0118_order_review_cost_cell_entry"
ENTRIES = "manual_settlement_cost_entries"
REVIEW = "mart_settlement_order_review"
TABLES = (ENTRIES, REVIEW)


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _indexes(conn, table: str) -> set[str]:
    return {i["name"] for i in sa.inspect(conn).get_indexes(table)}


def _entry(conn, *, scope: str, status: str = "pending_first", replaces: str | None = None) -> str:
    entry_id = str(uuid4())
    conn.execute(
        sa.text(
            f"insert into {ENTRIES} (id, store_id, msku, platform_order_no, scope_ref, "
            "purchase_cny, entry_kind, prefilled, status, version, actor_id, actor_role, "
            "replaces_entry_id) values (:id, '990000000000000001', 'SYN-001', :order, "
            ":scope, 4.7, 'confirm', '{}', :status, 1, 'tester', 'finance', :replaces)"
        ),
        {
            "id": entry_id,
            "order": scope.removeprefix("order:"),
            "scope": scope,
            "status": status,
            "replaces": replaces,
        },
    )
    return entry_id


def test_upgrade_adds_columns_and_indexes_matching_orm() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "costcell_up")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        assert _version(url, database) == [REVISION]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as conn:
                assert "replaces_entry_id" in _columns(conn, ENTRIES)
                assert {"review_hash", "calculated_at"} <= _columns(conn, REVIEW)
                assert {
                    "ix_manual_settlement_cost_entry_history",
                    "ix_manual_settlement_cost_entry_replaces",
                } <= _indexes(conn, ENTRIES)
            orm = f"costcell_orm_{uuid4().hex[:12]}"
            try:
                with engine.begin() as conn:
                    conn.execute(sa.text(f'CREATE SCHEMA "{orm}"'))
                with engine.begin() as conn:
                    conn.execute(sa.text(f'SET LOCAL search_path TO "{orm}", public'))
                    Base.metadata.create_all(
                        conn, tables=[Base.metadata.tables[n] for n in TABLES], checkfirst=False
                    )
                with engine.connect() as conn:
                    assert table_structure(conn, "public", TABLES) == table_structure(
                        conn, orm, TABLES
                    )
            finally:
                with engine.begin() as conn:
                    assert orm.startswith("costcell_orm_")
                    conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)


def test_downgrade_refuses_while_replaced_or_hashed_then_drops_only_its_own() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "costcell_down")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            # 成本格改了又改：新录入记着替换了谁，拒绝
            with engine.begin() as conn:
                old = _entry(conn, scope="order:SYN-ORDER-1", status="revoked")
                _entry(conn, scope="order:SYN-ORDER-1", replaces=old)
            denied = _alembic(url, database, BEFORE, command="downgrade")
            assert denied.returncode != 0
            assert "ROLLBACK BLOCKED" in denied.stderr + denied.stdout
            assert _version(url, database) == [REVISION]

            # 没有替换记录了，但审核行已写复审指纹，仍拒绝
            with engine.begin() as conn:
                conn.execute(sa.text(f"update {ENTRIES} set replaces_entry_id = null"))
                conn.execute(
                    sa.text(
                        f"insert into {REVIEW} (id, store_id, period_key, bill_month, line_key, "
                        "row_kind, transaction_types, reasons, settlement_amount_usd, "
                        "review_status, version, calc_version, content_hash, review_hash) "
                        "values (gen_random_uuid(), '990000000000000001', '2026-11-03', "
                        "'2026-10-01', 'syn-line-1', 'order', '[]', '[]', 0, 'auto', 1, 1, "
                        ":hash, :hash)"
                    ),
                    {"hash": "a" * 64},
                )
            still_denied = _alembic(url, database, BEFORE, command="downgrade")
            assert still_denied.returncode != 0
            assert "ROLLBACK BLOCKED" in still_denied.stderr + still_denied.stdout
            assert _version(url, database) == [REVISION]

            # 都清了：只删本迁移加的列和索引，表和行留着
            with engine.begin() as conn:
                conn.execute(sa.text(f"update {REVIEW} set review_hash = null"))
            allowed = _alembic(url, database, BEFORE, command="downgrade")
            assert allowed.returncode == 0, allowed.stderr
            assert _version(url, database) == [BEFORE]
            with engine.connect() as conn:
                assert "replaces_entry_id" not in _columns(conn, ENTRIES)
                assert not {"review_hash", "calculated_at"} & _columns(conn, REVIEW)
                assert not {
                    "ix_manual_settlement_cost_entry_history",
                    "ix_manual_settlement_cost_entry_replaces",
                } & _indexes(conn, ENTRIES)
                assert conn.scalar(sa.text(f"select count(*) from {ENTRIES}")) == 2
                assert conn.scalar(sa.text(f"select count(*) from {REVIEW}")) == 1
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
