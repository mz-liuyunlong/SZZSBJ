"""迁移 0106（沃尔玛 SEM 三张表）回滚保护：任何一张表有数据就拒绝回滚。

一次性 PostgreSQL 库，从空库升级到 0106 再回滚；
需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

import sqlalchemy as sa

from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic

SEM_0106 = "20261201_0106_walmart_sem_ads"
BEFORE_0106 = "20261128_0105_settlement_recalc_queue"
TABLES = (
    "ods_walmart_sem_billing_records",
    "ods_walmart_sem_performance_daily",
    "ods_walmart_sem_report_requests",
)


def test_downgrade_is_refused_while_sem_tables_have_data() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "semads")
    try:
        upgraded = _alembic(url, database, SEM_0106)
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "insert into ods_walmart_sem_report_requests (id, source_account_ref, "
                        "store_id, store_code, request_id, status, requested_at) values "
                        "(gen_random_uuid(), 'primary', '990000000000000001', 'SYN01', "
                        "'req-syn', 'submitted', now())"
                    )
                )
            denied = _alembic(url, database, BEFORE_0106, command="downgrade")
            assert denied.returncode != 0
            assert "ROLLBACK BLOCKED" in denied.stderr + denied.stdout
            with engine.connect() as conn:
                version = conn.execute(sa.text("select version_num from alembic_version"))
                assert version.scalar_one() == SEM_0106
            # 测试库里清空后才允许回滚，三张表随之删掉
            with engine.begin() as conn:
                conn.execute(sa.text("truncate ods_walmart_sem_report_requests"))
            allowed = _alembic(url, database, BEFORE_0106, command="downgrade")
            assert allowed.returncode == 0, allowed.stderr
            with engine.connect() as conn:
                for table in TABLES:
                    gone = conn.execute(sa.text(f"select to_regclass('public.{table}')"))
                    assert gone.scalar_one() is None
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
