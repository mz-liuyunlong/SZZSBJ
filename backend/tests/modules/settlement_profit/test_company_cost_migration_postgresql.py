"""迁移 0125（结算利润 SP-3a）：层二月表和 ORM 一致；设置键 CHECK 加 company_cost_entities；
月表有数据 / 已有 company_cost_entities 设置时拒绝降级，否则删表、CHECK 恢复原样。

一次性 PostgreSQL 库；需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

import sqlalchemy as sa

from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version

BEFORE = "20261216_0124_pmc_wfs_lingxing_shipments"
REVISION = "20261218_0125_settlement_profit_company_cost"
TABLE = "fact_settlement_company_cost_month"


def _columns(conn) -> dict[str, tuple[str, str]]:
    return {
        row.column_name: (row.data_type, row.is_nullable)
        for row in conn.execute(
            sa.text(
                "select column_name, data_type, is_nullable from information_schema.columns "
                "where table_name = :t"
            ),
            {"t": TABLE},
        )
    }


def _setting(conn, key: str) -> None:
    conn.execute(
        sa.text(
            "insert into cfg_finance_settlement_settings (id, setting_key, effective_month, value, "
            "updated_by, created_at, updated_at) values (gen_random_uuid(), :k, date '2026-10-01', "
            "cast('{}' as jsonb), 't', now(), now())"
        ),
        {"k": key},
    )


def test_upgrade_matches_orm_and_allows_the_new_setting_and_downgrade_is_guarded() -> None:
    from app.modules.settlement_profit.models import SETTING_KEYS, SettlementCompanyCostMonth

    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "sp3_cc")
    try:
        upgraded = _alembic(url, database, REVISION)
        assert upgraded.returncode == 0, upgraded.stderr
        assert _version(url, database) == [REVISION]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as conn:
                columns = _columns(conn)
            orm = SettlementCompanyCostMonth.__table__
            assert set(columns) == {c.name for c in orm.columns}
            for column in orm.columns:
                assert (columns[column.name][1] == "YES") == column.nullable, column.name
            assert "company_cost_entities" in SETTING_KEYS
            with engine.begin() as conn:
                _setting(conn, "company_cost_entities")
                conn.execute(
                    sa.text(
                        f"insert into {TABLE} (id, bill_month, input_hash, calc_version, "
                        "calculated_at) values (gen_random_uuid(), date '2026-10-01', 'h', 'v', "
                        "now())"
                    )
                )
            with engine.connect() as conn, conn.begin():
                try:
                    _setting(conn, "not_a_setting")
                except sa.exc.IntegrityError:
                    pass
                else:
                    raise AssertionError("unknown setting key was accepted")
            refused = _alembic(url, database, BEFORE, "downgrade")
            assert refused.returncode != 0 and "company cost month results exist" in refused.stderr
            with engine.begin() as conn:
                conn.execute(sa.text(f"delete from {TABLE}"))
            refused = _alembic(url, database, BEFORE, "downgrade")
            assert refused.returncode != 0
            assert "company_cost_entities settings exist" in refused.stderr
            assert _version(url, database) == [REVISION]
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "delete from cfg_finance_settlement_settings "
                        "where setting_key = 'company_cost_entities'"
                    )
                )
            down = _alembic(url, database, BEFORE, "downgrade")
            assert down.returncode == 0, down.stderr
            assert _version(url, database) == [BEFORE]
            with engine.connect() as conn:
                assert _columns(conn) == {}
            with engine.connect() as conn, conn.begin():
                try:
                    _setting(conn, "company_cost_entities")
                except sa.exc.IntegrityError:
                    pass
                else:
                    raise AssertionError("company_cost_entities accepted after downgrade")
            again = _alembic(url, database, REVISION)
            assert again.returncode == 0, again.stderr
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
