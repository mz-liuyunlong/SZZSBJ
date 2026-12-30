"""Run only against an explicitly supplied disposable PostgreSQL database."""

import os
from datetime import UTC, date, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.api import install_api_foundation
from app.core.auth import Principal, require_principal
from app.db.session import get_db_session
from app.modules.ads_campaigns.router import router
from scripts import sync_ads_sp_campaigns as sync
from scripts.sync_ads_sp_campaigns import InvalidReport, publish, read_pages, rollup


def test_existing_tables_only_scope_and_http():
    url = os.getenv("DELIVERY_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("isolated PostgreSQL required")
    engine = create_engine(url)
    with engine.connect() as conn, conn.begin() as tx:
        schema = "delivery_test_" + uuid4().hex
        conn.exec_driver_sql("CREATE SCHEMA " + schema)
        conn.exec_driver_sql("SET LOCAL search_path=" + schema)
        conn.exec_driver_sql("""
        CREATE TABLE biz_walmart_ad_campaign_catalog(
         advertiser_id text,campaign_id text,campaign_and_targeting_type text,
         campaign_kind text,classification_conflict boolean not null default false,
         campaign_name text,campaign_status text,first_seen_at timestamptz not null,
         last_seen_at timestamptz not null,source_blob_id uuid not null,payload_json jsonb not null,
         primary key(advertiser_id,campaign_id));
        CREATE TABLE dim_lingxing_stores(source_account_ref text,store_id text,store_name text,
          platform_code_raw text,platform_code text);
        INSERT INTO dim_lingxing_stores VALUES ('primary','1','CN2601-瑞盈龙盛','10008','walmart');
        CREATE TABLE products(id int,deleted_at timestamptz,sku text);
        CREATE TABLE dwd_lingxing_sku_identity_index(id int,source_account_ref text,
          lingxing_sku_code text,mapping_status text,product_id int,is_active boolean);
        CREATE TABLE dwd_lingxing_sku_product_info_current(identity_id int,source_account_ref text,
          lingxing_sku_code text,source_snapshot_id int,owner_uid text,owner_name text,
          product_developer_uid text,product_developer_name text);
        INSERT INTO dwd_lingxing_sku_identity_index VALUES (1,'primary','AA','confirmed',1,true),
          (2,'primary','BB','confirmed',2,true);
        INSERT INTO dwd_lingxing_sku_product_info_current VALUES
          (1,'primary','AA',1,'10','甲',null,null),(2,'primary','BB',2,'11','乙',null,null);
        CREATE TABLE dim_walmart_advertisers(source_account_ref text,advertiser_id text,
             store_id text, advertiser_name text);
        CREATE TABLE biz_walmart_ad_account_store_mapping(source_account_ref text,
             advertiser_id text,store_id text,mapping_status text,source_advertiser_name text,
             source_seller_name text);
        INSERT INTO dim_walmart_advertisers VALUES ('primary','8','1','Shop');
        INSERT INTO biz_walmart_ad_account_store_mapping VALUES ('primary','8','1','confirmed','A');
        CREATE TABLE app_user_roles(user_id int,role_id int);
        CREATE TABLE app_role_permissions(role_id int,permission_key text);
        CREATE TABLE app_role_data_scopes(role_id int,scope_type text,scope_value text);
        CREATE TABLE app_user_data_scopes(user_id int,scope_type text,scope_value text);
        CREATE TABLE app_user_data_scope_denials(user_id int,scope_type text);
        INSERT INTO app_user_roles VALUES(1,1),(1,2);
        INSERT INTO app_role_permissions VALUES(1,'page:ads:campaigns:view');
        INSERT INTO app_role_data_scopes VALUES(1,'store','1'),(1,'source_account','primary'),
            (2,'store','*'),(2,'source_account','*');
        """)
        conn.exec_driver_sql("""
          CREATE TABLE fact_walmart_ad_item_sp_daily (
            source_account_ref text,store_id text, advertiser_id text,ad_type text,
            campaign_id text,ad_group_id text,ad_item_id text,item_id text,
            business_date_la date,source_line_hash text,ad_spend_amount numeric,
            ad_spend_currency_code text,attributed_sales_amount numeric,
            attributed_sales_currency_code text,advertised_sku_sales_amount numeric,
            advertised_sku_sales_currency_code text,attributed_orders int,attributed_units int,
            num_ads_clicks int,num_ads_shown int,synced_at timestamptz
          );
          CREATE TABLE gov_walmart_ad_daily_coverage (source_account_ref text,advertiser_id text,
            business_date_la date,ad_type text,published_at timestamptz);
          CREATE TABLE dwd_walmart_ad_item_config_ext (
            source_account_ref text,advertiser_id text,campaign_id text,ad_group_id text,
            ad_item_id text,item_id text,campaign_name text,campaign_status_raw text,
            campaign_and_targeting_type text,ad_group_name text,ad_group_status_raw text,
            ad_name text,ad_status_raw text,bid_amount numeric,suggested_bid_amount numeric,
            review_status_raw text,entity_created_at_raw text,
            source_observed_at timestamptz,payload_json jsonb);
          CREATE TABLE fact_walmart_ad_item_sp_daily_ext(source_account_ref text,
            advertiser_id text,business_date_la date,source_line_hash text,
            other_sku_sales_amount numeric);
          CREATE TABLE dim_walmart_listings(source_account_ref text,store_id text,
            item_id text,title text,wfs_available_quantity numeric);
          INSERT INTO dim_walmart_listings VALUES ('primary','1','321','title',8);
          ALTER TABLE dim_walmart_listings ADD COLUMN local_sku text;
          UPDATE dim_walmart_listings SET local_sku=' aa ';
          INSERT INTO fact_walmart_ad_item_sp_daily VALUES
            ('primary','1','8','sp','21','22','23','321','2026-01-02','a',4,'USD',
              15,'USD',10,'USD',1,2,3,40,now());
          INSERT INTO gov_walmart_ad_daily_coverage VALUES
            ('primary','8','2026-01-02','sp',now());
        """)
        db = Session(bind=conn)

        assert db.scalar(text("SELECT to_regclass('fact_ads_delivery_daily')")) is None
        db.execute(
            text("""
            INSERT INTO dim_walmart_advertisers VALUES ('primary','9',NULL,'Shop');
            INSERT INTO biz_walmart_ad_account_store_mapping
              VALUES ('primary','9','2','confirmed','B');
            INSERT INTO dwd_walmart_ad_item_config_ext
              (source_account_ref,advertiser_id,campaign_id,ad_group_id,ad_item_id,item_id,
               campaign_name,campaign_status_raw,ad_group_name,bid_amount)
              VALUES ('primary','8','21','22','23','321','Real','enabled','group',1.25);
            INSERT INTO fact_walmart_ad_item_sp_daily
              SELECT source_account_ref,store_id,advertiser_id,ad_type,campaign_id,ad_group_id,
              ad_item_id,item_id,'2026-01-01','b',6,'USD',15,'USD',10,'USD',1,2,3,40,now()
              FROM fact_walmart_ad_item_sp_daily;
            INSERT INTO gov_walmart_ad_daily_coverage VALUES
              ('primary','8','2026-01-01','sp',now());
        """)
        )
        app = FastAPI()
        install_api_foundation(app)
        app.include_router(router)
        app.dependency_overrides[get_db_session] = lambda: db
        app.dependency_overrides[require_principal] = lambda: Principal(
            "1", frozenset({"page:ads:campaigns:view"})
        )
        client = TestClient(app)
        path = "/api/ads/campaigns"
        params = dict(start_date="2026-01-01", end_date="2026-01-02", ad_type="SP")
        la_day = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        roster = dict(params, start_date=la_day, end_date=la_day)
        legacy = client.get(path, params=roster).json()["data"]
        assert legacy["items"][0]["name"] == "Real" and legacy["summary"]["spend"] is None
        result = client.get(path, params=params)
        assert result.status_code == 200, result.text
        assert "listing;dur=" in result.headers["Server-Timing"]
        data = result.json()["data"]
        assert data["total"] == 1 and data["summary"]["spend"] == 10
        assert data["items"][0]["dailyBudget"] is None and data["items"][0]["name"] == "Real"
        assert data["items"][0]["account"] == "CN2601-瑞盈龙盛"
        assert data["items"][0]["owner"] == "甲"
        assert data["facets"]["owner"] == {"甲": 1}
        assert client.get(path, params=dict(params, owner="乙")).json()["data"]["total"] == 0
        with db.begin_nested() as fast:
            db.execute(
                text("""
                CREATE TABLE gov_raw_retention_policies(id uuid,policy_key text UNIQUE,
                  provider text,interface_key text,hot_retention_days int,archive_after_days int,
                  delete_after_days int,archive_required boolean,legal_hold boolean,
                  is_active boolean,
                  created_at timestamptz,updated_at timestamptz);
                INSERT INTO gov_raw_retention_policies(policy_key,is_active)
                VALUES ('lingxing-data-pages-walmart-ad-item-sp-list-v1',true);
                CREATE TABLE ods_api_raw_blobs(id uuid,response_hash text UNIQUE,payload_json jsonb,
                  payload_bytes integer,content_type text,storage_mode text,
                  retention_policy_id uuid,
                  received_at timestamptz,created_at timestamptz);
            """)
            )
            from app.modules.ads_foundation.guards_0158 import install
            from app.modules.ads_foundation.schema_0158 import metadata

            db.execute(text("CREATE TABLE dim_kw_term (id uuid PRIMARY KEY)"))
            names = (
                "biz_ads_campaign_config",
                "gov_ads_delivery_coverage",
                "mart_ads_campaign_daily",
                "fact_ads_delivery_daily",
            )
            for name in names:
                metadata.tables[name].create(conn)
            for ddl in install():
                if any(name in ddl for name in names):
                    conn.execute(text(ddl))
            db.execute(
                text("""
              ALTER TABLE gov_walmart_ad_daily_coverage
                ADD COLUMN run_id uuid DEFAULT gen_random_uuid(),
                ADD COLUMN row_count int DEFAULT 1, ADD COLUMN currency_code text DEFAULT 'USD',
                ADD COLUMN ad_spend_amount numeric;
              UPDATE gov_walmart_ad_daily_coverage SET ad_spend_amount=
                CASE WHEN business_date_la='2026-01-01' THEN 6 ELSE 4 END
            """)
            )
            empty = client.get(path, params=roster).json()["data"]
            assert empty["items"][0]["name"] == "Real" and empty["summary"]["spend"] is None
            assert rollup(db, date(2026, 1, 2), apply=False)[0] == 1
            assert db.scalar(text("select count(*) from mart_ads_campaign_daily")) == 0
            sample = dict(
                advertiserId=8,
                campaignName="Example",
                campaignStatus="enabled",
                campaignId=21,
                startDate="2026-06-03 00:00:00",
                endDate=None,
                budgetType="daily",
                totalBudget=None,
                dailyBudget=10.0,
                biddingStrategy={"strategy": "dynamic"},
                targetingType="auto",
            )
            day = date(2026, 12, 26)

            def fetch(body):
                assert body["operationSourceType"] == "gateway"
                assert body["advertiserIds"] == [8] and body["day"] == 14
                return {"code": 0, "data": {"total": 1, "list": [sample]}}

            def paged(body):
                start = (body["pageNum"] - 1) * body["pageSize"]
                rows = [
                    dict(sample, campaignId=i) for i in range(start + 1, min(start + 50, 952) + 1)
                ]
                return dict(code=0, data=dict(total=952, list=rows))

            reports, indexed = read_pages(paged, "8", day)
            assert len(reports) == 20 and len(indexed) == 952
            pages, configs = read_pages(fetch, "8", day)
            for _ in range(2):
                publish(db, "8", day, datetime.now(UTC), pages, configs)
            assert db.scalar(text("select count(*) from ods_api_raw_blobs")) == 1
            with pytest.raises(InvalidReport):
                read_pages(lambda _: pages[0], "9", day)
            with pytest.raises(InvalidReport):
                read_pages(lambda body: dict(code=0, data=dict(total=2, list=[sample])), "8", day)
            assert db.scalar(text("select count(*) from biz_walmart_ad_campaign_catalog")) == 0
            assert db.scalar(text("select count(*) from biz_ads_campaign_config")) == 1
            assert (
                db.scalar(
                    text("select count(*) from gov_ads_delivery_coverage where status='published'")
                )
                == 1
            )
            today = dict(params, start_date="2026-01-03", end_date="2026-01-03")
            current = client.get(path, params=today)
            assert current.status_code == 200, current.text
            config = current.json()["data"]["items"][0]
            assert config["dailyBudget"] == 10 and config["spend"] is None
            for raw in (None, "  "):
                with db.begin_nested() as trial:
                    db.execute(
                        text("UPDATE fact_walmart_ad_item_sp_daily SET ad_type='sv',store_id=:raw"),
                        dict(raw=raw),
                    )
                    db.execute(text("UPDATE gov_walmart_ad_daily_coverage SET ad_type='sv'"))
                    rollup(db, date(2026, 1, 2), apply=True)
                    assert db.execute(
                        text("""
                      SELECT c.store_id,m.spend_amount FROM biz_ads_campaign_config c
                      JOIN mart_ads_campaign_daily m ON c.id=m.campaign_ref WHERE c.ad_type='SV'
                    """)
                    ).one() == ("1", 4)
                    assert (
                        db.scalar(
                            text("SELECT store_id FROM fact_walmart_ad_item_sp_daily LIMIT 1")
                        )
                        == raw
                    )
                    assert (
                        db.scalar(
                            text(
                                "SELECT daily_budget FROM biz_ads_campaign_config "
                                "WHERE ad_type='SP'"
                            )
                        )
                        == 10
                    )
                    trial.rollback()
            for raw, account_store in (("2", "1"), (None, "2")):
                with db.begin_nested() as conflict:
                    db.execute(
                        text("UPDATE fact_walmart_ad_item_sp_daily SET store_id=:raw"),
                        dict(raw=raw),
                    )
                    db.execute(
                        text(
                            "UPDATE dim_walmart_advertisers SET store_id=:other "
                            "WHERE advertiser_id='8'"
                        ),
                        dict(other=account_store),
                    )
                    with pytest.raises(InvalidReport):
                        rollup(db, date(2026, 1, 2), apply=True)
                    conflict.rollback()
            assert client.get(path, params=params).json()["data"]["summary"]["spend"] == 10
            for _ in range(2):
                rollup(db, date(2026, 1, 2), apply=True)
            assert db.scalar(text("select count(*) from mart_ads_campaign_daily")) == 1
            assert db.scalar(text("select revision from mart_ads_campaign_daily")) == 1
            mixed = client.get(path, params=params).json()["data"]
            assert mixed["items"][0]["spend"] == 10 and mixed["items"][0]["owner"] == "甲"
            assert mixed["items"][0]["dailyBudget"] == 10
            rollup(db, date(2026, 1, 1), apply=True)
            assert client.get(path, params=params).json()["data"]["summary"]["spend"] == 10
            with db.begin_nested() as change:
                db.execute(
                    text("""
                UPDATE gov_walmart_ad_daily_coverage SET run_id=gen_random_uuid(),ad_spend_amount=9
                 WHERE business_date_la='2026-01-02';
                UPDATE fact_walmart_ad_item_sp_daily SET ad_spend_amount=9
                 WHERE business_date_la='2026-01-02';
                """)
                )
                assert client.get(path, params=params).json()["data"]["summary"]["spend"] == 15
                rollup(db, date(2026, 1, 2), apply=True)
                assert db.scalar(text("select max(revision) from mart_ads_campaign_daily")) == 2
                change.rollback()
            with db.begin_nested() as broken:
                db.execute(text("UPDATE gov_walmart_ad_daily_coverage SET row_count=2"))
                with pytest.raises(InvalidReport):
                    rollup(db, date(2026, 1, 1), apply=True)
                broken.rollback()
            with db.begin_nested() as extra:
                another = dict(sample, campaignId=25, dailyBudget=0, campaignName="Second")
                pages2, index2 = read_pages(
                    lambda _: dict(code=0, data=dict(total=2, list=[sample, another])), "8", day
                )
                publish(db, "8", day, datetime.now(UTC), pages2, index2)
                all_rows = client.get(path, params=params).json()["data"]
                assert all_rows["total"] == 2 and all_rows["summary"]["spend"] == 10
                assert all_rows["items"][1]["dailyBudget"] == 0
                assert all_rows["items"][1]["spend"] is None
                assert (
                    client.get(path, params=dict(params, owner="甲")).json()["data"]["total"] == 1
                )
                db.execute(
                    text(
                        "UPDATE biz_walmart_ad_account_store_mapping SET store_id='2' "
                        "WHERE advertiser_id='8'"
                    )
                )
                assert client.get(path, params=params).json()["data"]["total"] == 0
                extra.rollback()
            with db.begin_nested() as conflict:
                db.execute(text("UPDATE biz_ads_campaign_config SET config_source='other'"))
                with pytest.raises(InvalidReport):
                    publish(db, "8", day, datetime.now(UTC), pages, configs)
                conflict.rollback()
            db.execute(text("DROP TABLE dwd_lingxing_sku_identity_index"))
            quick = client.get(path, params=dict(params, include_owners=False))
            assert quick.status_code == 200, quick.text
            item = quick.json()["data"]["items"][0]
            assert item["startDate"] == "2026-06-03" and item["endDate"] == "--"
            assert item["dailyBudget"] == 10 and item["totalBudget"] == "--"
            assert item["budgetType"] == "每日预算" and item["biddingStrategy"] == "dynamic"
            assert item["spend"] == 10 and item["owner"] == "--"
            fast.rollback()
        with db.begin_nested() as multi:
            db.execute(
                text("""
               INSERT INTO dim_walmart_listings VALUES ('primary','1','322','title',2,'BB');
               INSERT INTO fact_walmart_ad_item_sp_daily
               SELECT source_account_ref,store_id,advertiser_id,ad_type,campaign_id,ad_group_id,
               '24','322',business_date_la,'bb',2,'USD',0,'USD',0,'USD',0,0,0,0,now()
               FROM fact_walmart_ad_item_sp_daily WHERE business_date_la='2026-01-02';
            """)
            )
            both = client.get(
                path, params=dict(params, owner=["甲", "乙"], account="CN2601-瑞盈龙盛")
            )
            assert both.json()["data"]["summary"]["spend"] == 12
            assert set(both.json()["data"]["items"][0]["owner"].split("、")) == {"甲", "乙"}
            assert both.json()["data"]["facets"]["owner"] == {"甲": 1, "乙": 1}
            db.execute(text("UPDATE dim_walmart_listings SET local_sku=NULL WHERE item_id='322'"))
            db.execute(
                text("INSERT INTO dim_walmart_listings VALUES ('primary','1','321','other',9,NULL)")
            )
            mixed = client.get(path, params=params).json()["data"]
            assert mixed["items"][0]["owner"] == "甲"
            assert mixed["facets"]["owner"] == {"甲": 1}
            assert mixed["summary"]["spend"] == 12
            unknown = client.get(path, params=dict(params, owner="未匹配")).json()["data"]
            assert unknown["total"] == 0
            multi.rollback()
        with db.begin_nested() as extra:
            db.execute(
                text("""
                UPDATE dwd_walmart_ad_item_config_ext
                SET campaign_and_targeting_type='sponsoredProducts+auto',
                    payload_json=jsonb_build_object('campaignDailyBudget',35,
                        'campaignStartDate','2025-06-10','campaignBudgetType','daily');
                INSERT INTO fact_walmart_ad_item_sp_daily
                SELECT source_account_ref,store_id,advertiser_id,ad_type,'42',ad_group_id,
                  ad_item_id,item_id,business_date_la,'c',0,'USD',0,'USD',0,'USD',
                  0,0,0,0,now()
                FROM fact_walmart_ad_item_sp_daily WHERE business_date_la='2026-01-02';
            """)
            )
            paged = dict(params, page_size=1)
            first = client.get(path, params=paged).json()["data"]
            assert first["total"] == 2 and len(first["items"]) == 1
            row = first["items"][0]
            assert row["target"] == "自动" and row["dailyBudget"] == 35
            assert row["startDate"] == "2025-06-10" and row["endDate"] == "--"
            assert row["clicks"] == 6 and row["impressions"] == 80 and row["orders"] == 2
            assert row["spend"] == 10 and row["sales"] == 30 and row["roas"] == 3
            assert row["ctr"] == 7.5 and row["spendShare"] == 100
            second = client.get(path, params=dict(paged, page=2)).json()["data"]
            assert second["summary"] == first["summary"]
            assert second["items"][0]["spend"] == 0
            assert second["items"][0]["acos"] is None
            by_clicks = client.get(path, params=dict(paged, sort="clicks", order="asc")).json()
            assert by_clicks["data"]["items"][0]["campaignId"] == "42"
            searched = client.get(path, params=dict(paged, keyword="REAL", status="enabled")).json()
            assert searched["data"]["total"] == 1
            assert client.get(path, params=dict(paged, sort="bogus")).status_code == 422
            extra.rollback()
        details = dict(params, source_account_ref="primary", store_id="2", advertiser_id="9")
        assert client.get(path + "/21/adItems", params=details).status_code == 403
        own = dict(details, store_id="1", advertiser_id="8")
        product = client.get(path + "/21/adItems", params=own)
        assert product.status_code == 200, product.text
        item = product.json()["data"]["items"][0]
        assert (
            item["availableQuantity"] == 8
            and item["spend"] == 10
            and item["bid"] == 1.25
            and item["productId"] == "321"
        )
        groups = client.get(path + "/21/adGroups", params=own).json()
        assert groups["data"]["items"][0]["entityId"] == "22"
        assert groups["meta"]["itemRollup"] is True
        for dim in ("keywords", "platforms", "pageTypes", "searchTerms"):
            assert client.get(path + "/21/" + dim, params=own).json()["data"]["items"] == []
        assert client.post(path, params=params).status_code == 405
        db.execute(
            text(
                "UPDATE gov_walmart_ad_daily_coverage SET published_at=NULL "
                "WHERE business_date_la='2026-01-01'"
            )
        )
        assert client.get(path, params=params).json()["data"]["summary"]["spend"] == 4
        db.execute(
            text("UPDATE biz_walmart_ad_account_store_mapping SET mapping_status='ambiguous'")
        )
        assert client.get(path, params=params).json()["data"]["total"] == 0
        assert client.get(path + "/21/adItems", params=own).status_code == 403
        db.execute(text("UPDATE dim_walmart_advertisers SET store_id=NULL"))
        db.execute(text("UPDATE biz_walmart_ad_account_store_mapping SET store_id=NULL"))
        ambiguous = dict(own, store_id="@unmapped")
        assert client.get(path + "/21/adItems", params=ambiguous).status_code == 403
        app.dependency_overrides[require_principal] = lambda: Principal(
            "1", frozenset({"page:ads:campaigns:view"}), is_super_admin=True
        )
        result = client.get(path, params=params).json()["data"]
        assert result["total"] == 1 and "店铺待确认" in result["items"][0]["account"]
        assert result["items"][0]["storeId"] == "@unmapped"
        assert result["items"][0]["owner"] == "未匹配"
        with db.begin_nested() as names:
            db.execute(
                text("""UPDATE biz_walmart_ad_account_store_mapping
                SET source_seller_name='CN2601-瑞盈龙盛' WHERE advertiser_id='8'""")
            )
            found = client.get(path, params=params).json()["data"]["items"][0]
            assert found["account"] == "CN2601-瑞盈龙盛" and found["owner"] == "甲"
            assert found["storeId"] == "@unmapped"
            names.rollback()
        assert client.get(path + "/21/adItems", params=own).status_code == 403
        item = client.get(path + "/21/adItems", params=ambiguous).json()["data"]["items"][0]
        assert item["spend"] == 4 and item["availableQuantity"] is None
        db.execute(
            text("""
            UPDATE biz_walmart_ad_account_store_mapping
              SET mapping_status='confirmed',store_id='2' WHERE advertiser_id='9';
            INSERT INTO dim_walmart_advertisers
            SELECT 'primary',i::text,NULL,'Account '||i FROM generate_series(10,17)i;
            INSERT INTO biz_walmart_ad_account_store_mapping
            SELECT 'primary',i::text,CASE WHEN i<14 THEN '1' END,
             CASE WHEN i<14 THEN 'confirmed' ELSE 'ambiguous' END,'A'
            FROM generate_series(10,17)i;
        """)
        )
        facets = client.get(path, params=params).json()["data"]["facets"]["account"]
        assert len(facets) == 7 and sum("店铺待确认" in key for key in facets) == 5
        app.dependency_overrides[require_principal] = lambda: Principal(
            "1", frozenset({"page:ads:campaigns:view"})
        )
        facets = client.get(path, params=params).json()["data"]["facets"]["account"]
        assert len(facets) == 1 and not any("店铺待确认" in key for key in facets)
        app.dependency_overrides[require_principal] = lambda: Principal("1")
        assert client.get(path, params=params).status_code == 403
        db.close()
        tx.rollback()


def test_locked_day_is_deferred_with_no_open_transaction(monkeypatch):
    url = os.getenv("DELIVERY_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("isolated PostgreSQL required")
    engine = create_engine(url)
    factory = sessionmaker(engine)
    busy, free = date(2001, 4, 2), date(2001, 4, 1)
    seen = []
    original = sync.rollup
    with engine.connect() as holder:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('ad-day:primary:2001-04-02',0))")
        )

        def aggregate(db, day, aid, apply):
            seen.append(day)
            if len(seen) == 1:
                return original(db, day, aid, apply)
            assert db.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"),
                dict(key=f"ad-day:primary:{day}"),
            )
            return (1, 1, 1)

        def release(seconds):
            assert seconds == 30 and seen == [busy, free]
            assert engine.pool.checkedout() == 1
            holder.rollback()

        monkeypatch.setattr(sync.time, "sleep", release)
        monkeypatch.setattr(sync, "rollup", aggregate)
        sync.sync_history(factory, [busy, free], None, True)
        assert seen == [busy, free, busy]
    engine.dispose()


@pytest.mark.parametrize("state", ["55P03", "40P01", "40001"])
def test_retry_does_not_refetch_sp(monkeypatch, state):
    from contextlib import contextmanager
    from types import SimpleNamespace

    calls = []

    @contextmanager
    def begin():
        yield object()

    def write(db, aid, day, seen, pages, campaigns):
        calls.append((db, pages))
        if len(calls) == 1:
            raise OperationalError(None, None, SimpleNamespace(sqlstate=state))

    monkeypatch.setattr(sync, "publish", write)
    monkeypatch.setattr(sync.time, "sleep", lambda _: None)
    sync.publish_with_retry(
        SimpleNamespace(begin=begin), "42", date(2001, 1, 1), datetime.now(UTC), [], {}
    )
    assert len(calls) == 2 and calls[0][0] is not calls[1][0] and calls[0][1] is calls[1][1]


def test_bounded_retries(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    delays = []
    monkeypatch.setattr(sync.time, "sleep", delays.append)
    factory = SimpleNamespace(begin=nullcontext)

    def locked(db, key):
        raise sync.DayBusy

    with pytest.raises(InvalidReport, match="exhausted: missing"):
        sync.retry_transactions(factory, ["missing"], locked, attempts=2)
    assert delays == [30]

    def fatal(db, key):
        raise OperationalError(None, None, SimpleNamespace(sqlstate="23514"))

    with pytest.raises(OperationalError):
        sync.retry_transactions(factory, ["fatal"], fatal)
    assert delays == [30]


def test_real_lock_timeout_rolls_back_before_retry(monkeypatch):
    url = os.getenv("DELIVERY_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("isolated PostgreSQL required")
    engine = create_engine(url)
    key = "delivery-" + uuid4().hex
    lock = text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))")
    attempts = []
    with engine.connect() as holder:
        holder.execute(lock, dict(key=key))

        def store(db, key):
            attempts.append(db)
            db.execute(text("SET LOCAL lock_timeout='50ms'"))
            db.execute(lock, dict(key=key))

        def release(_):
            assert not attempts[-1].in_transaction()
            holder.rollback()

        monkeypatch.setattr(sync.time, "sleep", release)
        sync.retry_transactions(sessionmaker(engine), [key], store, attempts=2)
        assert len(attempts) == 2 and attempts[0] is not attempts[1]
    engine.dispose()
