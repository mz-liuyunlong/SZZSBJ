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

        sql("""CREATE TABLE app_approval_requests(id uuid PRIMARY KEY, source_account_ref text,
                 business_ref text,approval_type text,
                status text,snapshot_hash text,snapshot jsonb)""")
        sql("ALTER TABLE biz_kw_source_event ADD term_id uuid")
        sql("ALTER TABLE ai_kw_listing_version ADD run_id uuid")
        sql("ALTER TABLE ai_kw_analysis_run ADD product_id uuid,ADD store_id text,ADD item_id text")
        sql("""CREATE TABLE gov_walmart_ad_daily_coverage(source_account_ref text,
                advertiser_id text,
            ad_type text, business_date_la date, currency_code text,
                run_id uuid,published_at timestamptz)""")
        legacy = EXTERNAL | {"app_approval_requests", "gov_walmart_ad_daily_coverage"}

        def reject(statement: str) -> None:
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                sql(statement)

        with Operations.context(MigrationContext.configure(conn)):
            migration["upgrade"]()
            assert set(sa.inspect(conn).get_table_names(schema=schema)) == set(ADS_TABLES) | legacy
            migration["downgrade"]()
            assert set(sa.inspect(conn).get_table_names(schema=schema)) == legacy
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
            reject(
                target.replace(
                    "observed_at,valid_from", "observed_at,valid_from,valid_until"
                ).replace("now(),now()", "now(),now(),now()+interval '3 hours'")
            )
            reject("DELETE FROM biz_ads_target")
            reject("TRUNCATE hist_ads_listing_owner")
            sql("UPDATE biz_ads_campaign_config SET store_id='s' WHERE source_account_ref='a'")
            listing = f"""INSERT INTO bridge_ads_campaign_listing
                (source_account_ref,campaign_ref,group_ref,store_id,item_id,ad_item_id,
                 match_status,valid_from) VALUES ('a',
                '{cid}','{gid}','s','i','ad','matched',now())"""
            reject(listing.replace("'s'", "'other'"))
            sql(listing)
            unresolved = listing.replace(f"'{gid}'", "NULL")
            sql(unresolved)
            reject(unresolved)
            gid2 = sql(group.replace("'3'", "'4'") + " RETURNING id").scalar_one()
            sql(listing.replace(str(gid), str(gid2)))
            tid = sql("select id from biz_ads_target where valid_until is null").scalar_one()
            action = f"""INSERT INTO biz_ads_term_action
                (source_account_ref,campaign_ref,group_ref,term_id,raw_term,action_group_id,
                 kind,target_ref,match_type,currency_code,actor_ref,reason,decided_at,status)
                VALUES ('a','{cid}','{gid}','{term}','k',gen_random_uuid(),'promote',
                        '{tid}','exact','USD','u','test',now(),'pending')"""
            reject(action.replace(str(gid), str(gid2)))
            aid = sql(action + " RETURNING id").scalar_one()
            coverage = """INSERT INTO gov_ads_delivery_coverage
              (source_account_ref,advertiser_id,ad_type,dimension,business_date_la,observed_at,
               row_count,expected_rows,store_id,pages,expected_pages,attribution_days)
              VALUES ('a','1','SP','searchTerms',current_date,
                now(),1,1,'s',1,1,14) RETURNING run_id"""
            run = sql(coverage).scalar_one()
            publish = f"""UPDATE gov_ads_delivery_coverage SET status='published',published_at=now()
                       WHERE run_id='{run}'"""
            reject(publish)
            report = """INSERT INTO fact_ads_delivery_daily
              (source_account_ref,store_id,advertiser_id,ad_type,dimension,business_date_la,
               campaign_id,entity_key,attributes,metrics,currency_code,attribution_days,
               source_blob_id,observed_at,run_id,searched_keyword,clicks)
              VALUES ('a','s','1','SP','searchTerms',current_date,'2','k','{}','{}','USD',
                       14,gen_random_uuid(),now(),'RUN','test',1)""".replace("RUN", str(run))
            reject(report.replace("'test'", "NULL"))
            reject(report.replace(",1)", ",-1)"))
            reject(report.replace("14,", "7,"))
            sql(report)
            reject(report)
            run7 = sql(coverage.replace(",14)", ",7)")).scalar_one()
            sql(report.replace("14,", "7,").replace(str(run), str(run7)))
            reject(publish.replace("SET ", "SET pages=2,"))
            sql(publish)
            reject("DELETE FROM fact_ads_delivery_daily")
            reject(report.replace("'k'", "'new'"))
            second = sql(coverage).scalar_one()
            sql(report.replace(str(run), str(second)))
            reject(publish.replace(str(run), str(second)))
            sql(f"UPDATE gov_ads_delivery_coverage SET status='superseded' WHERE run_id='{run}'")
            sql(publish.replace(str(run), str(second)))
            crun = sql(coverage.replace("searchTerms", "campaigns")).scalar_one()
            sql(report.replace("searchTerms", "campaigns").replace(str(run), str(crun)))
            mart = f"""INSERT INTO mart_ads_campaign_daily
              (source_account_ref,campaign_ref,business_date_la,currency_code,clicks,
                metric_source,published_at,run_id)
                VALUES ('a','{cid}',current_date,'USD',1,'campaigns',now(),'{crun}')"""
            reject(mart)
            sql(publish.replace(str(run), str(crun)))
            sql(mart)
            reject(f"UPDATE mart_ads_campaign_daily SET run_id='{run}'")
            view_id = sql(
                "INSERT INTO user_table_views VALUES(gen_random_uuid()) RETURNING id"
            ).scalar_one()
            sql(
                f"INSERT INTO biz_ads_view_filter(source_account_ref,view_id) "
                f"VALUES ('a','{view_id}')"
            )
            sql("DELETE FROM user_table_views")
            assert sql("SELECT count(*) FROM biz_ads_view_filter").scalar_one() == 0
            pool = """INSERT INTO biz_ads_budget_pool
              (source_account_ref,scope_kind,scope_key,period_kind,valid_from,
               currency_code,limit_amount,status) VALUES ('a',
                'store','s','day',now(),'USD',20,'ok')"""
            pid = sql(pool + " returning id").scalar_one()
            reject(f"UPDATE biz_ads_budget_pool SET parent_id='{pid}'")
            child = (
                pool.replace("status)", "status,parent_id)")
                .replace("'s'", "'c'")
                .replace("'ok')", f"'ok','{pid}')")
            )
            reject(child.replace("USD", "EUR"))
            child_id = sql(child + " RETURNING id").scalar_one()
            reject(f"UPDATE biz_ads_budget_pool SET parent_id='{child_id}' WHERE id='{pid}'")
            entry = f"""INSERT INTO fact_ads_budget_entry
               (source_account_ref,pool_id,currency_code,business_date_la,event_key,kind,
                amount,occurred_at) VALUES ('a','{pid}',
                'USD',current_date,'e','reserve',10,now())"""
            reject(entry.replace("USD", "EUR"))
            sql(entry)
            reject("UPDATE fact_ads_budget_entry SET amount=1")
            reject("UPDATE biz_ads_budget_pool SET currency_code='EUR'")
            prod = sql("INSERT INTO products VALUES(gen_random_uuid()) RETURNING id").scalar_one()
            plan = f"""INSERT INTO biz_ads_plan_version
               (source_account_ref,plan_id,version,kind,name,status,product_id,store_id)
               VALUES ('a',gen_random_uuid(),1,'plan','p','draft','{prod}','s')"""
            plan_id = sql(plan + " RETURNING id").scalar_one()
            reject(
                plan.replace("store_id)", "store_id,template_version_id)").replace(
                    "'s')", f"'s','{plan_id}')"
                )
            )
            unit = f"""INSERT INTO biz_ads_plan_unit
               (source_account_ref,plan_version_id,node_key,kind,ad_type,currency_code,parent_key)
               VALUES ('a','{plan_id}','c','campaign','SP','USD',NULL)"""
            uid = sql(unit + " returning id").scalar_one()
            sub = unit.replace("'c','campaign'", "'g','group'").replace("NULL", "'c'")
            reject(sub.replace("'group'", "'item'"))
            reject(sub.replace("'SP'", "'SB'"))
            sql(sub)
            sql(sub.replace("'g','group'", "'i','item'").replace("'c'", "'g'"))
            bind = f"""INSERT INTO biz_ads_plan_binding
               (source_account_ref,unit_id,campaign_ref,store_id,item_id,deployment_key,
                object_kind,platform_object_id,origin,valid_from)
               VALUES ('a','{uid}','{cid}','s','i','key','campaign','2','manual',now())"""
            reject(bind.replace("'s'", "'other'"))
            sql(bind)
            operation = """INSERT INTO biz_ads_operation
              (source_account_ref,scope_key,action,origin,actor_ref,reason,idempotency_key,
               desired_state) VALUES ('a','item','create','manual','u','wfs','launch:auto','{}')"""
            op_id = sql(operation + " returning id").scalar_one()
            reject(operation)
            sql(operation.replace("launch:auto", "launch:manual"))
            reject("UPDATE biz_ads_operation SET status='running'")
            review = f"""INSERT INTO fact_ads_action_review
              (source_account_ref,operation_id,term_action_id,baseline_start_la,start_date_la,
              window_days,as_of,baseline,outcome)
              VALUES ('a','{op_id}','{aid}',current_date-1,current_date,1,now(),'{{}}','{{}}')"""
            reject(review)
            sql(f"UPDATE biz_ads_term_action SET operation_id='{op_id}'")
            sql(review)
            approval = uuid4()
            start = f"""UPDATE biz_ads_operation SET status='running',
              approval_request_id='{approval}',approval_snapshot_hash=repeat('a',64)
              WHERE id='{op_id}'"""
            reject(start)
            sql(f"""INSERT INTO app_approval_requests VALUES
              ('{approval}','a','{op_id}','ads_operation','submitted',repeat('a',64),
               jsonb_build_object('scope_key','item','action',
                'create','desired_state','{{}}'::jsonb))""")
            reject(start)
            sql("UPDATE app_approval_requests SET status='approved'")
            reject(start.replace("repeat('a',64)", "''"))
            reject(start.replace("repeat('a',64)", "repeat('b',64)"))
            reject(start.replace("SET ", "SET desired_state='[1]',"))
            sql(start)
            reject("UPDATE biz_ads_operation SET desired_state='[2]'")
            decision = """INSERT INTO fact_ads_decision
              (source_account_ref,trigger_key,scope_key,decision_key,origin,evaluated_at,
              input_snapshot,reason,result,proposal)
              VALUES ('a','wfs','item','d','rule',now(),'{}','stock','execute',
              '{"action":"create","desired_state":{}}') RETURNING id"""
            did = sql(decision).scalar_one()
            proposal = operation.replace("desired_state)", "decision_id,desired_state)").replace(
                "launch:auto", f"simulated','{did}"
            )
            simulated = sql(proposal + " RETURNING id").scalar_one()
            sql(f"UPDATE app_approval_requests SET business_ref='{simulated}'")
            reject(start.replace(str(op_id), str(simulated)))
            reject("UPDATE fact_ads_decision SET simulation=false")
            reject(
                operation.replace(
                    "desired_state)", "decision_id,approval_required,status,desired_state)"
                ).replace("launch:auto", f"sim','{did}',false,'running")
            )
            reject(
                operation.replace("launch:auto", "bad")
                .replace("desired_state)", "attempt_count,desired_state)")
                .replace("'bad',", "'bad',4,")
            )
            reject("""INSERT INTO biz_ads_control
              (source_account_ref,scope_key,kind,reason,actor_ref,valid_from,allow_stock_recovery)
              VALUES ('a','item','manual','hold','u',now(),true)""")
            with (
                pytest.raises(sa.exc.DBAPIError, match="ADS_FOUNDATION_NONEMPTY"),
                conn.begin_nested(),
            ):
                migration["downgrade"]()
            assert sql("SELECT count(*) FROM biz_ads_operation").scalar_one() == 3
            assert set(sa.inspect(conn).get_table_names(schema=schema)) == set(ADS_TABLES) | legacy
        tx.rollback()
