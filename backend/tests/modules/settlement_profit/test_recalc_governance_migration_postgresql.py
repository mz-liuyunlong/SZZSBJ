"""迁移 0115（重算治理）：回填、种子、与 ORM 一致、回滚保护。

一次性 PostgreSQL 库，先升到 0114 放几行队列再升 0115；
和 ORM 比结构前先升到 head：后面的迁移会接着改这几张表（0121 让控制表多一个 control_key 取值），
ORM 是 head 的样子，停在 0115 比会误报。
需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa

from app.db.base import Base

# 导入即把三张表登记到 Base.metadata
from app.modules.settlement_profit import models  # noqa: F401
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee_migration import table_structure

BEFORE = "20261208_0114_wfs_pending_creation"
REVISION = "20261209_0115_settlement_recalc_governance"
QUEUE = "settlement_recalc_queue"
CONTROL = "ops_settlement_recalc_control"
CONTROL_LOG = "ops_settlement_recalc_control_log"
TABLES = (QUEUE, CONTROL, CONTROL_LOG)


def _queue_row(conn, *, period: str, status: str, started: bool) -> None:
    started_at = "now() - interval '30 minutes'" if started else "null"
    conn.execute(
        sa.text(
            f"insert into {QUEUE} (id, source_account_ref, store_id, period_key, status, "
            "generation, requested_count, requested_at, started_at) values "
            "(gen_random_uuid(), 'primary', '990000000000000001', :period, :status, 1, 1, "
            f"now() - interval '1 hour', {started_at})"
        ),
        {"period": period, "status": status},
    )


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def test_upgrade_backfills_queue_seeds_paused_and_matches_orm() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "recalcgov_up")
    try:
        before = _alembic(url, database, BEFORE)
        assert before.returncode == 0, before.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.begin() as conn:
                _queue_row(conn, period="2026-11-03", status="queued", started=False)
                _queue_row(conn, period="2026-11-10", status="running", started=True)
            upgraded = _alembic(url, database, REVISION)
            assert upgraded.returncode == 0, upgraded.stderr
            assert _version(url, database) == [REVISION]
            with engine.connect() as conn:
                rows = conn.execute(
                    sa.text(
                        "select period_key, heartbeat_at is not distinct from started_at, "
                        "not_before = requested_at, last_input_fingerprint, last_outcome "
                        f"from {QUEUE} order by period_key"
                    )
                ).all()
                # 已在队列里的行升级后照常可领：not_before = requested_at；心跳从开始时间算
                assert [tuple(r) for r in rows] == [
                    ("2026-11-03", True, True, None, None),
                    ("2026-11-10", True, True, None, None),
                ]
                control = conn.execute(
                    sa.text(f"select control_key, paused, paused_by from {CONTROL}")
                ).all()
                assert [tuple(r) for r in control] == [
                    ("order_review_recalc", True, "migration_0115")
                ]
                assert conn.scalar(sa.text(f"select count(*) from {CONTROL_LOG}")) == 0

            # 和 ORM 比的是迁移链最后的样子（见文件头）
            to_head = _alembic(url, database, "head")
            assert to_head.returncode == 0, to_head.stderr
            orm = f"recalcgov_orm_{uuid4().hex[:12]}"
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
                    assert orm.startswith("recalcgov_orm_")
                    conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)


def test_downgrade_refuses_while_running_or_logged_then_drops_only_its_own() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "recalcgov_down")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            # 有 worker 正在算：拒绝
            with engine.begin() as conn:
                _queue_row(conn, period="2026-11-03", status="running", started=True)
            denied = _alembic(url, database, BEFORE, command="downgrade")
            assert denied.returncode != 0
            assert "ROLLBACK BLOCKED" in denied.stderr + denied.stdout
            assert _version(url, database) == [REVISION]

            # 没在算了，但有人暂停过：操作记录不能丢，仍拒绝
            with engine.begin() as conn:
                conn.execute(sa.text(f"update {QUEUE} set status = 'done'"))
                conn.execute(
                    sa.text(
                        f"insert into {CONTROL_LOG} (id, action, actor_id) "
                        "values (gen_random_uuid(), 'pause', 'tester')"
                    )
                )
            still_denied = _alembic(url, database, BEFORE, command="downgrade")
            assert still_denied.returncode != 0
            assert "ROLLBACK BLOCKED" in still_denied.stderr + still_denied.stdout
            assert _version(url, database) == [REVISION]

            # 都清了：只删本迁移加的列和表，队列表和里面的行留着
            with engine.begin() as conn:
                conn.execute(sa.text(f"delete from {CONTROL_LOG}"))
            allowed = _alembic(url, database, BEFORE, command="downgrade")
            assert allowed.returncode == 0, allowed.stderr
            assert _version(url, database) == [BEFORE]
            with engine.connect() as conn:
                for table in (CONTROL, CONTROL_LOG):
                    assert conn.scalar(sa.text(f"select to_regclass('public.{table}')")) is None
                assert not {"heartbeat_at", "not_before", "last_input_fingerprint"} & _columns(
                    conn, QUEUE
                )
                assert conn.scalar(sa.text(f"select count(*) from {QUEUE}")) == 1

            # 再升回来：种子重新落一行
            again = _alembic(url, database, REVISION)
            assert again.returncode == 0, again.stderr
            with engine.connect() as conn:
                assert conn.scalar(sa.text(f"select count(*) from {CONTROL} where paused")) == 1
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
