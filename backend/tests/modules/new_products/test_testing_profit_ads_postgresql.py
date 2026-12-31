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
                    advertiser_id text, item_id text, ad_item_id text, campaign_id text,
                    ad_group_id text, source_observed_at timestamptz, payload_json jsonb
                );
                create temp table biz_ads_campaign_config(
                    source_account_ref text, store_id text, advertiser_id text, ad_type text,
                    campaign_id text, campaign_name text, start_date_la date, config_source text
                );
                create temp table fact_walmart_ad_item_sp_daily(
                    source_account_ref text, store_id text, item_id text, advertiser_id text,
                    campaign_id text, business_date_la date
                );
                create temp table dwd_walmart_ad_item_config_ext(
                    source_account_ref text, item_id text, advertiser_id text,
                    campaign_id text, source_observed_at timestamptz
                );
                create temp table mart_daily_sales_item_day(
                    source_account_ref text, store_id text, item_id text, business_date_la date,
                    order_count int, sales_qty int
                );
                insert into biz_walmart_ad_account_store_mapping values ('a','s','x','confirmed');
                insert into biz_walmart_ad_item_history values
                    ('x','i','1','2','3','2026-12-21 12:00Z',
                     '{"campaignName":"SKU-12.11","firstEnabledAt":"2026-12-20T12:00:00Z"}');
                insert into biz_ads_campaign_config values
                    ('a','s','x','SP','2','SKU-12.11','2026-12-10','queryCampaignSpList'),
                    ('a','other','x','SP','2','wrong','2026-11-01','queryCampaignSpList'),
                    ('a','s','x','SP','4','no suffix','2026-12-16','queryCampaignSpList'),
                    ('a','s','x','SP','5','SKU-10.01','2027-01-01','queryCampaignSpList');
                insert into fact_walmart_ad_item_sp_daily values
                    ('a','s','i','x','4','2026-12-19'),('a','s','j','x','4','2026-12-19');
                insert into dwd_walmart_ad_item_config_ext values
                    ('a','k','x','5','2026-12-21 12:00Z'),('a','p','x','2','2026-12-21 12:00Z');
                insert into mart_daily_sales_item_day
                select 'a','s','i',date '2026-12-10'+n,1,1 from unnest(array[-1,1,13,14]) n;
            """)
            keys = [("a", "s", item) for item in ("i", "j", "k", "p")] + [("a", "other", "i")]
            cutoff = date(2026, 12, 30)
            marks = {key[:2]: cutoff for key in keys}
            result = load_speed(db, keys, cutoff, marks)
            speed = result[keys[0]]
            assert speed["speed_start_la"] == date(2026, 12, 10)
            assert speed["speed_start_source"] == "campaign_start"
            assert speed["first_order_day"] == 2
            assert speed["effective_orders_14d"] == 2
            assert result[keys[1]]["speed_start_la"] == date(2026, 12, 16)
            assert result[keys[2]]["speed_start_source"] == "pending"
            assert result[keys[3]]["speed_start_la"] == date(2026, 12, 10)
            assert result[keys[4]]["speed_start_source"] == "pending"

            db.exec_driver_sql("update biz_ads_campaign_config set start_date_la=null")
            missing = load_speed(db, keys, cutoff, marks)[keys[0]]
            assert missing["speed_start_source"] == "pending"
            assert missing["effective_orders_14d"] is None
    finally:
        engine.dispose()
