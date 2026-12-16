"""迁移 0123（结算利润 SP-2）：登记 4 个动作权限；权限分给角色时拒绝降级，否则只删这 4 个键。
另：调整表部分唯一索引（同一笔生效中的指定 / 改按销售额分最多一条）：
和 ORM 一致、已有重复拒绝升级、降级删掉。

一次性 PostgreSQL 库；需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version

BEFORE = "20261215_0122_woo_site_coverage"
REVISION = "20261215_0123_settlement_profit_review_permissions"
KEYS = {
    "action:finance:settlement-profit:adjust",
    "action:finance:settlement-profit:review1",
    "action:finance:settlement-profit:review2",
    "action:finance:settlement-profit:export",
}


INDEX = "uq_manual_settlement_adjustments_one_active"


_REVIEW_HASH_COLUMN = sa.text(
    "select data_type, character_maximum_length, is_nullable from information_schema.columns "
    "where table_name = 'fact_settlement_store_month_items' and column_name = 'review_hash'"
)


def _indexdef(conn) -> str | None:
    return conn.scalar(
        sa.text("select indexdef from pg_indexes where indexname = :n"), {"n": INDEX}
    )


def _adjustment(conn, line_key: str, key: str, kind: str = "assign_item") -> None:
    conn.execute(
        sa.text(
            "insert into manual_settlement_order_adjustments (id, store_id, bill_month, line_key, "
            "kind, target_item_id, reason, status, review_status, version, idempotency_key, "
            "actor_id, actor_role, created_at, updated_at) values (cast(:id as uuid), 's1', "
            "date '2026-10-01', :line, :kind, '111', 'r', 'active', 'pending_first', 1, :key, "
            "'u', 'r', now(), now())"
        ),
        {"id": str(uuid4()), "line": line_key, "kind": kind, "key": key},
    )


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


def test_one_active_assignment_index_matches_orm_and_refuses_existing_duplicates() -> None:
    from app.modules.settlement_profit.models import (
        ADJUSTMENT_ONE_ACTIVE_INDEX,
        ADJUSTMENT_ONE_ACTIVE_WHERE,
        SettlementOrderAdjustment,
        SettlementStoreMonthItem,
    )

    url = admin_url()
    database = create_database(url, "sp2_idx")
    try:
        assert _alembic(url, database, BEFORE).returncode == 0
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            # 0121 时已有两条生效中的指定（同一笔）→ 升级拒绝，版本不动
            with engine.begin() as conn:
                _adjustment(conn, "s1|2026-10-01|unassigned_bill|x", "k1")
                _adjustment(conn, "s1|2026-10-01|unassigned_bill|x", "k2")
                _adjustment(conn, "s1|2026-10-01|unassigned_bill|y", "k3", kind="note")
                _adjustment(conn, "s1|2026-10-01|unassigned_bill|y", "k4", kind="note")
            refused = _alembic(url, database, REVISION)
            assert refused.returncode != 0
            assert "more than one active assignment" in refused.stderr
            assert _version(url, database) == [BEFORE]
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "update manual_settlement_order_adjustments set status = 'revoked' "
                        "where idempotency_key = 'k2'"
                    )
                )
            upgraded = _alembic(url, database, REVISION)
            assert upgraded.returncode == 0, upgraded.stderr
            with engine.connect() as conn:
                indexdef = _indexdef(conn)
            assert indexdef is not None and "UNIQUE" in indexdef and "(line_key)" in indexdef
            assert "status" in indexdef and "sales_weight" in indexdef
            orm = next(
                i
                for i in SettlementOrderAdjustment.__table__.indexes
                if i.name == ADJUSTMENT_ONE_ACTIVE_INDEX
            )
            assert orm.unique and [c.name for c in orm.columns] == ["line_key"]
            assert str(orm.dialect_options["postgresql"]["where"]) == ADJUSTMENT_ONE_ACTIVE_WHERE
            # 店铺级项目表的审核依据指纹列（终审第 3 轮）：可空、varchar(64)，和 ORM 一致
            with engine.connect() as conn:
                column = conn.execute(_REVIEW_HASH_COLUMN).one_or_none()
            assert column == ("character varying", 64, "YES")
            orm_column = SettlementStoreMonthItem.__table__.c.review_hash
            assert orm_column.nullable and orm_column.type.length == 64
            # 生效中的第二条指定被数据库拒绝；普通备注（k3、k4 两条）不受限
            with engine.connect() as conn, conn.begin():
                try:
                    _adjustment(conn, "s1|2026-10-01|unassigned_bill|x", "k5")
                except sa.exc.IntegrityError as exc:
                    assert INDEX in str(exc.orig)
                else:
                    raise AssertionError("second active assignment was accepted")
            down = _alembic(url, database, BEFORE, "downgrade")
            assert down.returncode == 0, down.stderr
            with engine.connect() as conn:
                assert _indexdef(conn) is None
                assert conn.execute(_REVIEW_HASH_COLUMN).one_or_none() is None
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
