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
