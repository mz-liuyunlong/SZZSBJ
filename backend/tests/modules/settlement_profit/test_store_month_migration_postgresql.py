"""迁移 0121（结算利润 SP-1）：升级后结构和 ORM 一致、种子和权限、部分唯一索引、回滚保护。

一次性 PostgreSQL 库；需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.db.base import Base
from app.modules.settlement_profit import models  # noqa: F401  登记表
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee_migration import table_structure

BEFORE = "20261214_0120_listing_rerun"
REVISION = "20261214_0121_settlement_profit_store_month"
PROFIT = "mart_settlement_profit_item_month"
QUEUE = "settlement_store_month_recalc_queue"
CONTROL = "ops_settlement_recalc_control"
TABLES = (PROFIT, QUEUE, CONTROL)
STORE = "990000000000000001"


def _profit_row(conn, *, item_id: str | None, msku: str | None, fx_status: str = "missing") -> None:
    conn.execute(
        sa.text(
            f"insert into {PROFIT} (id, store_id, item_id, msku, bill_month, calc_version, "
            "content_hash, fx_status) values (gen_random_uuid(), :store, :item, :msku, "
            "'2026-10-01', 1, 'h', :fx)"
        ),
        {"store": STORE, "item": item_id, "msku": msku, "fx": fx_status},
    )


def test_upgrade_matches_orm_seeds_control_and_permissions() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "sp1_up")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        assert _version(url, database) == [REVISION]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as conn:
                control = conn.execute(
                    sa.text(f"select control_key, paused from {CONTROL} order by control_key")
                ).all()
                assert ("store_month_recalc", False) in [tuple(r) for r in control]
                keys = set(
                    conn.scalars(
                        sa.text(
                            "select permission_key from app_permissions "
                            "where permission_key like '%settlement-profit%'"
                        )
                    )
                )
                assert {
                    "page:finance:settlement-profit:view",
                    "action:finance:settlement-profit:recalc",
                } <= keys
            orm = f"sp1_orm_{uuid4().hex[:12]}"
            try:
                with engine.begin() as conn:
                    conn.execute(sa.text(f'CREATE SCHEMA "{orm}"'))
                with engine.begin() as conn:
                    conn.execute(sa.text(f'SET LOCAL search_path TO "{orm}", public'))
                    Base.metadata.create_all(
                        conn, tables=[Base.metadata.tables[n] for n in TABLES], checkfirst=False
                    )
                with engine.connect() as conn:
                    # 0121 predates the two manual fee columns. Compare the full
                    # current model separately after upgrading to the sample fee revision.
                    expected = table_structure(conn, orm, TABLES)
                    for col in ("sample_fee_usd", "sample_fee_cny"):
                        expected[PROFIT]["columns"].pop(col)
                    assert table_structure(conn, "public", TABLES) == expected
                latest = _alembic(url, database, "20261231_0168_sample_fees")
                assert latest.returncode == 0, latest.stderr
                manual = "manual_settlement_sample_fees"
                with engine.begin() as conn:
                    conn.execute(sa.text(f'SET LOCAL search_path TO "{orm}", public'))
                    Base.metadata.tables[manual].create(conn)
                with engine.connect() as conn:
                    tables = (*TABLES, manual)
                    assert table_structure(conn, "public", tables) == table_structure(
                        conn, orm, tables
                    )
            finally:
                with engine.begin() as conn:
                    assert orm.startswith("sp1_orm_")
                    conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)


def test_item_or_msku_and_partial_unique_indexes() -> None:
    url = admin_url()
    database = create_database(url, "sp1_keys")
    try:
        assert _alembic(url, database, REVISION).returncode == 0
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.begin() as conn:
                _profit_row(conn, item_id="111", msku=None)
                _profit_row(conn, item_id=None, msku="SYN-A", fx_status="mixed")
                # 同店同月同 ItemID 不能两行；同店同月同 MSKU（没有 ItemID）不能两行
            for item, msku in (("111", None), (None, "SYN-A")):
                with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
                    _profit_row(conn, item_id=item, msku=msku)
            # 两个都没有 → 拒绝
            with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
                _profit_row(conn, item_id=None, msku=None)
            # 有 ItemID 的行和没有 ItemID、MSKU 相同的行可以并存
            with engine.begin() as conn:
                _profit_row(conn, item_id="222", msku="SYN-A")
            # mixed 时汇率必须为空
            with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
                conn.execute(sa.text(f"update {PROFIT} set fx_rate = 7 where fx_status = 'mixed'"))
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)


def test_downgrade_refuses_with_results_or_pending_queue_then_restores() -> None:
    url = admin_url()
    database = create_database(url, "sp1_down")
    try:
        assert _alembic(url, database, REVISION).returncode == 0
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.begin() as conn:
                _profit_row(conn, item_id="111", msku=None)
            denied = _alembic(url, database, BEFORE, command="downgrade")
            assert denied.returncode != 0 and "rollback blocked" in denied.stderr + denied.stdout
            assert _version(url, database) == [REVISION]

            with engine.begin() as conn:
                conn.execute(sa.text(f"delete from {PROFIT}"))
                conn.execute(
                    sa.text(
                        f"insert into {QUEUE} (id, store_id, bill_month, status, generation, "
                        "requested_count, requested_at) values (gen_random_uuid(), '*', "
                        "'2026-10-01', 'queued', 1, 1, now())"
                    )
                )
            still = _alembic(url, database, BEFORE, command="downgrade")
            assert still.returncode != 0 and "rollback blocked" in still.stderr + still.stdout

            with engine.begin() as conn:
                conn.execute(sa.text(f"update {QUEUE} set status = 'done'"))
                conn.execute(
                    sa.text(
                        f"update {CONTROL} set paused = true "
                        "where control_key = 'store_month_recalc'"
                    )
                )
            paused = _alembic(url, database, BEFORE, command="downgrade")
            assert paused.returncode != 0 and "rollback blocked" in paused.stderr + paused.stdout

            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        f"update {CONTROL} set paused = false "
                        "where control_key = 'store_month_recalc'"
                    )
                )
            allowed = _alembic(url, database, BEFORE, command="downgrade")
            assert allowed.returncode == 0, allowed.stderr
            assert _version(url, database) == [BEFORE]
            with engine.connect() as conn:
                inspector = sa.inspect(conn)
                assert QUEUE not in inspector.get_table_names()
                columns = {c["name"]: c for c in inspector.get_columns(PROFIT)}
                assert "msku" not in columns and not columns["item_id"]["nullable"]
                keys = [tuple(u["column_names"]) for u in inspector.get_unique_constraints(PROFIT)]
                assert ("store_id", "item_id", "bill_month") in keys
                assert [
                    tuple(r) for r in conn.execute(sa.text(f"select control_key from {CONTROL}"))
                ] == [("order_review_recalc",)]
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
