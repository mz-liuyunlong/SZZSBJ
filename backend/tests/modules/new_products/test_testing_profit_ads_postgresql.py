"""Ad spend must remain grouped by scoped identity and cutoff, even with no rows."""

import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text

from app.core.config import Settings, get_test_database_url
from app.modules.approvals.workbench_purchase_read import _page_sql
from app.modules.new_products.testing_profit import _ADS_SQL, keys_json, scoped_keys


@pytest.fixture
def ads_database_url():
    # The general backend job has no DB. A configured but invalid URL must still fail.
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("Requires an isolated PostgreSQL test database")
    return get_test_database_url(Settings())


def test_page_aggregation_retains_empty_and_partial_spend(ads_database_url):
    engine = create_engine(ads_database_url)
    try:
        with engine.connect() as db:
            db.execute(
                text("""
                create temp table fact_walmart_ad_item_sp_daily (
                    id serial, source_account_ref text, store_id text, item_id text,
                    business_date_la date, ad_spend_amount numeric, ad_spend_currency_code text
                ) on commit drop
            """)
            )
            db.execute(
                text("""
                insert into fact_walmart_ad_item_sp_daily values
                  (1,'a','s','i','2026-10-01',2.1234,'USD'),
                  (2,'a','s','i','2026-10-02',9,'CNY'),
                  (3,'a','s','i','2026-10-02',null,'USD'),
                  (4,'a','s','i','2026-10-03',5,'USD'),
                  (5,'b','s','i','2026-10-01',7,'USD'),
                  (6,'a','x','i','2026-10-01',8,'USD')
            """)
            )
            requested = scoped_keys([("a", "s", "i"), ("a", "s", "i"), ("a", "s", "empty")])
            rows = db.execute(
                _ADS_SQL, {"wanted": keys_json(requested), "cutoff": date(2026, 10, 2)}
            ).all()
            assert sorted(rows) == [
                ("a", "s", "empty", 0, 0, None),
                ("a", "s", "i", 3, 2, Decimal("2.1234")),
            ]
            per_item = '[{"account":"a","store":"s","item":"i","cutoff":"2026-10-01"}]'
            assert db.execute(_page_sql(_ADS_SQL), {"wanted": per_item}).one() == (
                "a",
                "s",
                "i",
                1,
                0,
                Decimal("2.1234"),
            )
    finally:
        engine.dispose()


def test_progress_jit_setting_ends_with_read_transaction(ads_database_url):
    from sqlalchemy.orm import Session

    from app.modules.new_products.sku_progress_router import _progress_read

    engine = create_engine(ads_database_url)
    try:
        with engine.connect() as conn, Session(conn) as db:
            original = db.scalar(text("SHOW jit"))
            db.rollback()
            db.execute(text("SET TRANSACTION READ ONLY"))
            assert _progress_read(db) is db
            assert db.scalar(text("SHOW jit")) == "off"
            assert db.scalar(text("SHOW transaction_read_only")) == "on"
            db.rollback()
            assert db.scalar(text("SHOW jit")) == original
    finally:
        engine.dispose()


def test_ad_speed_postgres_window(ads_database_url):
    from app.modules.new_products.ad_speed import load_speed

    engine = create_engine(ads_database_url)
    try:
        with engine.connect() as db:
            db.exec_driver_sql("""
                create temp table biz_walmart_ad_account_store_mapping(
                source_account_ref text, store_id text, advertiser_id text, mapping_status text
                );
                create temp table biz_walmart_ad_item_history(
                advertiser_id text, item_id text, ad_item_id text, campaign_id text, ad_group_id
                text, source_observed_at timestamptz, payload_json jsonb
                );
                create temp table biz_ads_campaign_config(
                    source_account_ref text, store_id text, advertiser_id text, ad_type text,
                    campaign_id text, campaign_name text, start_date_la date,
                    observed_at timestamptz
                );
                create temp table fact_walmart_ad_item_sp_daily(
                source_account_ref text, store_id text, item_id text, advertiser_id text,
                campaign_id text, business_date_la date, source_line_hash text
                );
                create temp table fact_walmart_ad_item_sp_daily_ext(
                source_account_ref text, advertiser_id text, business_date_la date,
                source_line_hash text, source_observed_at timestamptz, payload_json jsonb
                );
                create temp table mart_listing_ad_status_current(
                source_account_ref text, store_id text, item_id text, source_observed_at
                timestamptz, ad_enabled bool, evidence_json jsonb
                );
                create temp table biz_new_product_registry(
                source_account_ref text, store_id text, item_id text, id int
                );
                create temp table biz_new_product_performance_current(
                registry_id int, data_coverage_json jsonb
                );
                create temp table mart_daily_sales_item_day(
                source_account_ref text, store_id text, item_id text, business_date_la date,
                order_count int, sales_qty int
                );
                insert into biz_walmart_ad_account_store_mapping values ('a','s','x','confirmed');
                insert into biz_walmart_ad_item_history values
                ('x','i','1','2','3','2026-11-20 12:00Z',
                '{"campaignStatus":"paused","adGroupStatus":"enabled",
                "adStatus":"enabled","reviewStatus":"approved"}'),
                ('x','i','1','2','3','2026-11-27 12:00Z',
                '{"campaignStatus":"live","adGroupStatus":"enabled",
                "adStatus":"enabled","reviewStatus":"approved"}');
                insert into mart_daily_sales_item_day select 'a','s','i',date '2026-11-27'+n,1,1
                from unnest(array[-1,3,13,14]) n;
            """)
            keys = [("a", "s", "i"), ("a", "other", "i")]
            cutoff = date(2026, 12, 11)
            result = load_speed(db, db, keys, cutoff, {key[:2]: cutoff for key in keys})
            assert result[keys[0]]["speed_start_la"] == date(2026, 11, 27)
            assert result[keys[0]]["first_order_day"] == 4
            assert result[keys[0]]["effective_orders_14d"] == 2
            assert result[keys[1]]["speed_start_source"] == "pending"

            db.exec_driver_sql("""
                insert into biz_ads_campaign_config values
                ('a','s','x','SP','2','SKU-AI-JZB-12.11','2026-12-10','2026-12-21 12:00Z'),
                ('a','other','x','SP','2','wrong-11.01','2026-11-01','2026-12-21 12:00Z');
                -- The original day 15 above is already the new day 1 (December 11).
                insert into mart_daily_sales_item_day
                select 'a','s','i',date '2026-12-11'+n,1,1 from unnest(array[13,14]) n;
                insert into biz_new_product_registry values ('a','s','i',1);
                insert into biz_new_product_performance_current values
                (1,'{"new_products_score_facts_v2":{"speed_start_la":"2026-12-21",
                     "speed_start_source":"observed"}}');
            """)
            cutoff = date(2026, 12, 30)
            speed = load_speed(db, db, keys, cutoff, {("a", "s"): cutoff})[keys[0]]
            assert speed["speed_start_la"] == date(2026, 12, 11)
            assert speed["speed_start_source"] == "campaign_name"
            assert speed["first_order_day"] == 1
            assert speed["effective_orders_14d"] == 2

            db.exec_driver_sql("""
                update biz_walmart_ad_item_history set payload_json =
                    payload_json || '{"campaignName":"SKU-12.09"}'::jsonb;
                delete from biz_ads_campaign_config where store_id='s';
            """)
            speed = load_speed(db, db, keys, cutoff, {("a", "s"): cutoff})[keys[0]]
            assert speed["speed_start_la"] == date(2026, 12, 9)
    finally:
        engine.dispose()
