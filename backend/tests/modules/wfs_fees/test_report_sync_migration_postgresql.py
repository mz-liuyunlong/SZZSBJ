"""迁移 0119（WFS 费用报表自动拉取）：与 ORM 一致、回滚保护。

一次性 PostgreSQL 库；需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa

from app.db.base import Base

# 导入即把表登记到 Base.metadata
from app.modules.settlement_profit import models as _sp  # noqa: F401
from app.modules.wfs_fees import models as _files  # noqa: F401
from app.modules.wfs_fees import report_models as _jobs  # noqa: F401
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee_migration import table_structure

BEFORE = "20261211_0118_order_review_cost_cell_entry"
REVISION = "20261212_0119_wfs_fee_report_sync"
JOBS = "ops_walmart_wfs_report_jobs"
FILES = "raw_walmart_wfs_fee_files"
SNAPSHOTS = "ods_walmart_review_accelerator_snapshots"
TABLES = (JOBS, FILES, SNAPSHOTS)
STORE = "990000000000000001"


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _job(conn, report_type: str) -> None:
    conn.execute(
        sa.text(
            f"insert into {JOBS} (id, source_account_ref, store_id, store_code, report_type, "
            "period_start, period_end, origin, requested_by, status, submit_attempts, polls, "
            "remote_failures, import_failures, file_ids, next_action_at) values (:id, 'primary', "
            ":store, 'ZZ1', :type, '2026-12-12', '2026-12-12', 'schedule', 'synthetic', "
            "'imported', 0, 0, 0, 0, '[]', now())"
        ),
        {"id": str(uuid4()), "store": STORE, "type": report_type},
    )


def test_upgrade_matches_orm_and_whitelist_takes_review_accelerator() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "wfsreport_up")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        assert _version(url, database) == [REVISION]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as conn:
                assert {"walmart_status", "warnings", "dispatch_token", "dispatched_at"} <= (
                    _columns(conn, JOBS)
                )
                assert {"archive_skipped", "archive_skip_reason"} <= _columns(conn, FILES)
                assert "date_range" in _columns(conn, SNAPSHOTS)
            with engine.begin() as conn:
                _job(conn, "REVIEW_ACCELERATOR")
            orm = f"wfsreport_orm_{uuid4().hex[:12]}"
            try:
                with engine.begin() as conn:
                    conn.execute(sa.text(f'CREATE SCHEMA "{orm}"'))
                with engine.begin() as conn:
                    conn.execute(sa.text(f'SET LOCAL search_path TO "{orm}", public'))
                    Base.metadata.create_all(
                        conn, tables=[Base.metadata.tables[n] for n in TABLES], checkfirst=False
                    )
                with engine.connect() as conn:
                    expected = table_structure(conn, orm, TABLES)
                    # Revision 0119 predates the finance gateway's single new column.
                    historical = table_structure(conn, "public", TABLES)
                    assert "submission_ref" not in historical[JOBS]["columns"]
                    expected_column = expected[JOBS]["columns"]["submission_ref"]
                    assert expected_column == ("VARCHAR(160)", True)
                    historical[JOBS]["columns"]["submission_ref"] = expected_column
                    assert historical == expected

                migrated = _alembic(url, database, "20261222_0131_wfs_ref")
                assert migrated.returncode == 0, migrated.stderr
                with engine.begin() as conn:
                    assert table_structure(conn, "public", TABLES) == expected
                    assert (
                        conn.scalar(
                            sa.text(f"select count(*) from {JOBS} where submission_ref is null")
                        )
                        == 1
                    )
                    conn.execute(sa.text(f"update {JOBS} set submission_ref = 'wfs:report:test'"))
                blocked = _alembic(
                    url, database, "20261221_0130_ads_rbac_merge", command="downgrade"
                )
                assert blocked.returncode != 0
                assert "WFS_SUBMISSION_REFERENCES_IN_USE" in blocked.stderr + blocked.stdout
                with engine.begin() as conn:
                    conn.execute(sa.text(f"update {JOBS} set submission_ref = null"))
                restored = _alembic(
                    url, database, "20261221_0130_ads_rbac_merge", command="downgrade"
                )
                assert restored.returncode == 0, restored.stderr
                with engine.connect() as conn:
                    assert "submission_ref" not in _columns(conn, JOBS)
            finally:
                with engine.begin() as conn:
                    assert orm.startswith("wfsreport_orm_")
                    conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)


def test_downgrade_refuses_while_new_data_exists_then_restores_the_old_shape() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "wfsreport_down")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.begin() as conn:
                _job(conn, "REVIEW_ACCELERATOR")
            denied = _alembic(url, database, BEFORE, command="downgrade")
            assert denied.returncode != 0
            assert "ROLLBACK BLOCKED" in denied.stderr + denied.stdout
            assert _version(url, database) == [REVISION]

            with engine.begin() as conn:
                conn.execute(sa.text(f"delete from {JOBS}"))
                conn.execute(
                    sa.text(
                        f"insert into {FILES} (id, source_account_ref, store_id, fee_source, "
                        "origin, file_name, sha256, storage_path, archive_skipped, row_count, "
                        "rows_new, rows_duplicate, status, actor) values (:id, 'primary', :store, "
                        "'settlement', 'sync', 'x.csv', :sha, null, true, 0, 0, 0, 'empty', "
                        "'synthetic')"
                    ),
                    {"id": str(uuid4()), "store": STORE, "sha": "0" * 64},
                )
            still_denied = _alembic(url, database, BEFORE, command="downgrade")
            assert still_denied.returncode != 0
            assert "ROLLBACK BLOCKED" in still_denied.stderr + still_denied.stdout

            with engine.begin() as conn:
                conn.execute(sa.text(f"delete from {FILES}"))
                _job(conn, "SETTLEMENT")
            allowed = _alembic(url, database, BEFORE, command="downgrade")
            assert allowed.returncode == 0, allowed.stderr
            assert _version(url, database) == [BEFORE]
            with engine.connect() as conn:
                assert not {"walmart_status", "warnings", "dispatch_token"} & _columns(conn, JOBS)
                assert not {"archive_skipped", "archive_skip_reason"} & _columns(conn, FILES)
                assert "date_range" not in _columns(conn, SNAPSHOTS)
                assert conn.scalar(sa.text(f"select count(*) from {JOBS}")) == 1
            with engine.begin() as conn:
                try:
                    _job(conn, "REVIEW_ACCELERATOR")
                    raise AssertionError("old whitelist must reject REVIEW_ACCELERATOR")
                except sa.exc.IntegrityError:
                    conn.rollback()
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
