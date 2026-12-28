"""0158 contract and migration tests. Only run DDL inside a fresh test schema."""

import os
import runpy
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import make_url

from app.modules.ads_foundation.models import ADS_TABLES
from app.modules.ads_foundation.schema_0158 import EXTERNAL, TABLES

ROOT = Path(__file__).resolve().parents[2]
REV = ROOT / "alembic/versions/20261228_0158_ads_foundation.py"


def test_storage_inventory_and_defaults() -> None:
    assert len(ADS_TABLES) == 39
    for table in TABLES:
        assert table.comment and table.name not in EXTERNAL
        assert not table.c.source_account_ref.nullable
        assert set(table.c.keys()) == set(ADS_TABLES[table.name].c.keys())
        assert table.name in (ROOT.parent / "docs/ads-foundation.md").read_text()
        assert table.primary_key.columns.keys() == ["id"]
        for column in table.c:
            if isinstance(column.type, sa.DateTime):
                assert column.type.timezone
    for name, key, value in [
        ("biz_ads_rule_version", "enabled", "false"),
        ("biz_ads_calendar", "enabled", "false"),
        ("fact_ads_decision", "simulation", "true"),
        ("biz_ads_operation", "approval_required", "true"),
    ]:
        assert str(ADS_TABLES[name].c[key].server_default.arg) == value  # type: ignore[union-attr]


def test_postgresql_ads_migration() -> None:
    raw = os.getenv("ADS_FOUNDATION_TEST_URL")
    if not raw:
        pytest.skip("set ADS_FOUNDATION_TEST_URL to a disposable local PostgreSQL test database")
    url = make_url(raw)
    if (
        url.host not in {"localhost", "127.0.0.1", "::1"}
        or url.query
        or url.drivername != "postgresql+psycopg"
        or not (url.database or "").endswith("_test")
    ):
        pytest.fail("requires local disposable *_test database")
    migration = runpy.run_path(str(REV))
    engine = sa.create_engine(url)
    with engine.connect() as conn, conn.begin() as tx:
        schema = "ads_test_" + uuid4().hex
        sql = conn.exec_driver_sql
        sql(f"CREATE SCHEMA {schema}")
        sql(f"SET LOCAL search_path TO {schema}")
        for name in EXTERNAL:
            sql(
                f"CREATE TABLE {name}(id uuid PRIMARY KEY, source_account_ref text, "
                "UNIQUE(source_account_ref,id))"
            )

        def reject(statement: str) -> None:
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                sql(statement)

        with Operations.context(MigrationContext.configure(conn)):
            migration["upgrade"]()
            assert (
                set(sa.inspect(conn).get_table_names(schema=schema)) == set(ADS_TABLES) | EXTERNAL
            )
            migration["downgrade"]()
            assert set(sa.inspect(conn).get_table_names(schema=schema)) == EXTERNAL
            migration["upgrade"]()
            insert = """INSERT INTO biz_ads_campaign_config
              (source_account_ref,advertiser_id,ad_type,campaign_id,campaign_name,campaign_status,
              currency_code,config_source,observed_at,config_hash,config_quality,daily_budget)
              VALUES ('a','1','SP','2','example','live','USD','report',now(),'h','complete',10)"""
            cid = sql(insert + " RETURNING id").scalar_one()
            reject(insert)
            sql(insert.replace("'a'", "'b'"))
            reject(insert.replace("'a'", "'c'").replace(",10)", ",-1)"))
            group = f"""INSERT INTO biz_ads_ad_group
              (source_account_ref,campaign_ref,ad_group_id,name,status,currency_code,observed_at)
              VALUES ('a','{cid}','3','g','live','USD',now())"""
            reject(group.replace("'a'", "'b'"))
            gid = sql(group + " RETURNING id").scalar_one()
            term = sql(
                "INSERT INTO dim_kw_term VALUES(gen_random_uuid()) RETURNING id"
            ).scalar_one()
            target = f"""INSERT INTO biz_ads_target
              (source_account_ref,campaign_ref,group_ref,target_key,scope_kind,kind,
               negative,term_id,match_type,bid,currency_code,status,observed_at,valid_from)
              VALUES ('a','{cid}','{gid}','k','group','keyword',false,'{term}','exact',0.4,
                      'USD','live',now(),now())"""
            reject(target.replace("false", "true"))
            sql(target)
            reject(target)
            sql("UPDATE biz_ads_target SET valid_until=valid_from+interval '1 day'")
            sql(target.replace("now(),now()", "now(),now()+interval '1 day'"))
            report = """INSERT INTO fact_ads_delivery_daily
              (source_account_ref,store_id,advertiser_id,ad_type,dimension,business_date_la,
               campaign_id,entity_key,attributes,metrics,currency_code,attribution_days,
               source_blob_id,observed_at)
              VALUES ('a','s','1','SP','searchTerms',current_date,'2','k','{}','{}','USD',
                       14,gen_random_uuid(),now())"""
            sql(report)
            reject(report)
            sql(report.replace("14,", "7,"))
            coverage = """INSERT INTO gov_ads_delivery_coverage
              (source_account_ref,advertiser_id,ad_type,dimension,business_date_la,observed_at,
               row_count,expected_rows,status,published_at)
              VALUES ('a','1','SP','config',current_date,now(),10,10,'published',now())"""
            reject(coverage.replace("10,10", "9,10"))
            sql(coverage)
            reject(coverage)
            operation = """INSERT INTO biz_ads_operation
              (source_account_ref,scope_key,action,origin,actor_ref,reason,idempotency_key,
               desired_state) VALUES ('a','item','create','rule','u','wfs','launch:auto','{}')"""
            sql(operation)
            reject(operation)
            sql(operation.replace("launch:auto", "launch:manual"))
            reject("UPDATE biz_ads_operation SET status='running'")
            reject("""INSERT INTO biz_ads_control
              (source_account_ref,scope_key,kind,reason,actor_ref,valid_from,allow_stock_recovery)
              VALUES ('a','item','manual','hold','u',now(),true)""")
            with (
                pytest.raises(sa.exc.DBAPIError, match="ADS_FOUNDATION_NONEMPTY"),
                conn.begin_nested(),
            ):
                migration["downgrade"]()
            assert sql("SELECT count(*) FROM biz_ads_operation").scalar_one() == 2
            assert (
                set(sa.inspect(conn).get_table_names(schema=schema)) == set(ADS_TABLES) | EXTERNAL
            )
        tx.rollback()
