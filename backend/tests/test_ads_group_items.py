import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.api import ApiError, api_error_handler
from app.core.auth import Principal, require_principal
from app.db.session import get_db_session
from app.modules.ads_group_items.router import PAGE, GroupQuery, grants, router

URL = "/api/ads/ad-groups/items"


def test_contract():
    app = FastAPI()
    app.include_router(router)
    assert URL in app.openapi()["paths"]
    assert GroupQuery(item_id=" 0001 ").item_id == "0001"
    with pytest.raises(ValueError):
        GroupQuery(page_size=101)
    assert not grants(None, Principal("fixture", frozenset({PAGE})))


@pytest.fixture
def db():
    dsn = os.environ.get("ADS_GROUP_TEST_DSN")
    if not dsn:
        pytest.skip("isolated local PostgreSQL required")
    engine = create_engine(dsn)
    assert engine.url.host in {"127.0.0.1", "localhost"}
    with Session(engine) as session:
        session.execute(
            text("""
          SET LOCAL search_path=pg_temp;
          CREATE TEMP TABLE app_user_roles(user_id int,role_id int);
          CREATE TEMP TABLE app_role_permissions(role_id int,permission_key text);
          CREATE TEMP TABLE app_role_data_scopes(role_id int,scope_type text,scope_value text);
          CREATE TEMP TABLE app_user_data_scopes(user_id int,scope_type text,scope_value text);
          CREATE TEMP TABLE app_user_data_scope_denials(user_id int,scope_type text);
          INSERT INTO app_user_roles VALUES(1,1),(1,2);
          INSERT INTO app_role_data_scopes VALUES(1,'source_account','acct'),(1,'store','a'),
            (2,'store','*'),(2,'source_account','*');
          CREATE TEMP TABLE dim_lingxing_stores(source_account_ref text,store_id text,
            store_name text,platform_code text,platform_code_raw text,platform_name_raw text);
          INSERT INTO dim_lingxing_stores VALUES('acct','a','Shop','walmart',null,null);
          CREATE TEMP TABLE dwd_walmart_ad_item_config_ext AS
            SELECT acct source_account_ref,'adv' advertiser_id,c campaign_id,'G' ad_group_id,
              ad ad_item_id,item item_id,'Group' ad_group_name,'Test' campaign_name,
              now() source_observed_at,'sponsoredProducts' campaign_type_raw
            FROM (VALUES ('acct','C','1','001'),('acct','C','2','002'),
              ('acct','C','3','001'),('acct','C','4','hidden'),
              ('acct','D','5','unknown'),('other','C','6','other')) v(acct,c,ad,item);
          CREATE TEMP TABLE fact_walmart_ad_item_sp_daily AS
            SELECT *, current_date business_date_la,'sp' ad_type,
              CASE ad_item_id WHEN '4' THEN 'b' WHEN '5' THEN NULL ELSE 'a' END store_id
            FROM dwd_walmart_ad_item_config_ext;
          INSERT INTO fact_walmart_ad_item_sp_daily
            SELECT *,current_date-1,'sp','a' FROM dwd_walmart_ad_item_config_ext
            WHERE ad_item_id IN ('4','5');
        """)
        )
        session.execute(text("insert into app_role_permissions values(1,:page)"), {"page": PAGE})
        yield session
        session.rollback()
    engine.dispose()


def test_scoped_query(db):
    app = FastAPI()
    app.include_router(router)
    app.add_exception_handler(ApiError, api_error_handler)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_principal] = lambda: Principal("1")
    assert TestClient(app).get(URL).status_code == 403
    app.dependency_overrides[require_principal] = lambda: Principal("1", frozenset({PAGE}))
    client = TestClient(app)
    result = client.get(URL, params={"item_id": "001", "group": "gro"}).json()["data"]
    assert result["total"] == 1
    assert result["rows"][0]["item_ids"] == ["001", "002"]
    assert result["stores"] == [{"id": "a", "name": "Shop"}]
    for key, value in [("item_id", "hidden"), ("store_id", "b"), ("item_id", "unknown")]:
        assert client.get(URL, params={key: value}).json()["data"]["total"] == 0
    db.execute(text("insert into app_user_data_scope_denials values(1,'store')"))
    assert client.get(URL).status_code == 403
    app.dependency_overrides[require_principal] = lambda: Principal("1", is_super_admin=True)
    data = client.get(URL, params={"page_size": 1, "page": 2}).json()["data"]
    assert data["total"] == 3
    assert data["rows"][0]["item_ids"] == ["unknown"]
    assert data["rows"][0]["stores"] == ["未匹配店铺"]
    assert client.get(URL, params={"page": 4, "page_size": 1}).json()["data"]["rows"] == []


def test_account_store_pairs_do_not_cross_roles(db):
    db.execute(text("INSERT INTO app_user_roles VALUES (1,3)"))
    db.execute(text("INSERT INTO app_role_permissions VALUES (3,:page)"), {"page": PAGE})
    db.execute(
        text("""
            INSERT INTO app_role_data_scopes VALUES
            (3,'source_account','other'), (3,'store','b')
        """)
    )
    # Role 2 has wildcards but cannot access the page.
    assert sorted(grants(db, Principal("1")), key=lambda pair: pair["account"]) == [
        {"account": "acct", "store": "a"},
        {"account": "other", "store": "b"},
    ]
