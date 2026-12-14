"""迁移 0122（结算利润 SP-2）：登记 4 个动作权限；权限分给角色时拒绝降级，否则只删这 4 个键。

一次性 PostgreSQL 库；需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version

BEFORE = "20261214_0121_settlement_profit_store_month"
REVISION = "20261215_0122_settlement_profit_review_permissions"
KEYS = {
    "action:finance:settlement-profit:adjust",
    "action:finance:settlement-profit:review1",
    "action:finance:settlement-profit:review2",
    "action:finance:settlement-profit:export",
}


def _keys(conn) -> set[str]:
    return set(
        conn.scalars(
            sa.text(
                "select permission_key from app_permissions "
                "where permission_key like 'action:finance:settlement-profit:%'"
            )
        )
    )


def test_upgrade_registers_four_actions_and_downgrade_is_guarded() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "sp2_perm")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        assert _version(url, database) == [REVISION]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as conn:
                keys = _keys(conn)
                assert KEYS <= keys and "action:finance:settlement-profit:recalc" in keys
                orders = conn.execute(
                    sa.text(
                        "select permission_key, sort_order, page_key from app_permissions "
                        "where permission_key = any(:keys) order by sort_order"
                    ),
                    {"keys": sorted(KEYS)},
                ).all()
                assert [r.sort_order for r in orders] == [70082, 70083, 70084, 70085]
                assert {r.page_key for r in orders} == {"finance_settlement_profit"}
            role_id = str(uuid4())
            now = datetime.now(UTC)
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "insert into app_roles (id, role_key, name, description, is_system, "
                        "created_at, updated_at, version) values (cast(:id as uuid), 'zz-sp2', "
                        "'ZZ SP2', null, 0, :now, :now, 1)"
                    ),
                    {"id": role_id, "now": now},
                )
                conn.execute(
                    sa.text(
                        "insert into app_role_permissions (role_id, permission_key, created_at) "
                        "values (cast(:id as uuid), :key, :now)"
                    ),
                    {"id": role_id, "key": "action:finance:settlement-profit:review1", "now": now},
                )
            refused = _alembic(url, database, BEFORE, "downgrade")
            assert refused.returncode != 0
            assert "permissions are assigned to roles" in refused.stderr
            assert _version(url, database) == [REVISION]
            with engine.begin() as conn:
                conn.execute(
                    sa.text("delete from app_role_permissions where role_id = cast(:id as uuid)"),
                    {"id": role_id},
                )
            down = _alembic(url, database, BEFORE, "downgrade")
            assert down.returncode == 0, down.stderr
            assert _version(url, database) == [BEFORE]
            with engine.connect() as conn:
                keys = _keys(conn)
                assert not (KEYS & keys) and "action:finance:settlement-profit:recalc" in keys
            again = _alembic(url, database, REVISION)
            assert again.returncode == 0, again.stderr
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
