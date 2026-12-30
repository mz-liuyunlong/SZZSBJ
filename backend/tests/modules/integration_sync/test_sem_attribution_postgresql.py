"""Run against the disposable CI PostgreSQL database, never production."""

import ast
import inspect
import json
import os
import textwrap
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, text

from app.core.config import Settings, get_test_database_url
from app.modules.integration_sync.data_pages_business_rules_v2 import DataPagesRealSyncRunner


@pytest.mark.skipif(
    os.getenv("WALMART_ORDER_IDENTITY_DB_TESTS") != "1",
    reason="CI-only isolated PostgreSQL integration test",
)
def test_sem_only_multi_msku_and_account_scoping_postgresql() -> None:
    """Execute the exact MART CTE against an isolated PostgreSQL connection."""
    url = get_test_database_url(Settings())
    parsed = urlparse(
        url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql")
    )
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.path == "/walmart_order_identity_test"

    method_source = textwrap.dedent(
        inspect.getsource(DataPagesRealSyncRunner._refresh_daily_sales_mart)
    )
    tree = ast.parse(method_source)
    statements = [
        call.args[0].value
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "text"
        and call.args
        and isinstance(call.args[0], ast.Constant)
        and isinstance(call.args[0].value, str)
    ]
    target = next(
        statement
        for statement in statements
        if "with s as (" in statement and "insert into mart_daily_sales_item_day" in statement
    )
    ctes = target.split("insert into mart_daily_sales_item_day", 1)[0]
    query = ctes + (
        "select k.store_id,k.item_id,k.msku,coalesce(sem.sem_ad_spend,0) sem_spend, "
        "coalesce(a.ad_spend,0) standard_spend "
        "from k left join a using(business_date_la,source_account_ref,store_id,item_id,msku) "
        "left join sem_resolved sem on sem.sem_date=k.business_date_la "
        "and sem.store_id=k.store_id and sem.item_id=k.item_id and sem.msku=k.msku "
        "order by k.store_id,k.item_id,k.msku"
    )

    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                # TEMP tables shadow public tables for this one connection.
                conn.exec_driver_sql(
                    "create temporary table fact_walmart_sales_item_daily ("
                    "business_date_la date,source_account_ref text,store_id text,item_id text,"
                    "msku text,local_sku text,product_name text,sales_qty numeric,"
                    "order_count numeric,sales_amount numeric,sales_currency_code text,"
                    "allocation_status text)"
                )
                conn.exec_driver_sql(
                    "create temporary table fact_walmart_ad_item_sp_daily ("
                    "business_date_la date,source_account_ref text,store_id text,item_id text,"
                    "msku text,ad_spend_amount numeric,advertiser_id text,ad_type text)"
                )
                conn.exec_driver_sql(
                    "create temporary table after_sales_refund_items ("
                    "source_account_ref text,platform_code text,refund_effective boolean,"
                    "purchase_time_at timestamp,store_id text,item_id text,msku text,"
                    "local_sku text,return_qty numeric,refund_amount numeric)"
                )
                conn.exec_driver_sql(
                    "create temporary table fact_walmart_sample_order_items ("
                    "source_account_ref text,business_date_utc_minus_7 date,store_id text,"
                    "item_id text,msku text,local_sku text,platform_order_no text,"
                    "quantity numeric,unit_price_amount numeric,is_valid_sample boolean,"
                    "sample_rule_version text)"
                )
                conn.exec_driver_sql(
                    "create temporary table dim_walmart_listings ("
                    "source_account_ref text,store_id text,item_id text,msku text)"
                )
                conn.execute(
                    text("insert into dim_walmart_listings values (:account,:store,:item,:msku)"),
                    [
                        {
                            "account": "account-a",
                            "store": "store-a",
                            "item": "12345678901",
                            "msku": "M1",
                        },
                        {
                            "account": "account-a",
                            "store": "store-a",
                            "item": "12345678902",
                            "msku": "M2",
                        },
                        {
                            "account": "account-b",
                            "store": "store-b",
                            "item": "12345678903",
                            "msku": "M3",
                        },
                    ],
                )
                # Disputed SP must neither create a sales key nor mask independent SEM.
                conn.execute(
                    text(
                        "INSERT INTO fact_walmart_ad_item_sp_daily VALUES "
                        "(:day,'account-a','store-a','12345678901','M1',11,'888','sp'),"
                        "(:day,'account-a','store-a','98765432101','wrong',7,'888','sp'),"
                        "(:day,'account-a','store-a','12345678902','M2',19,'888','sv')"
                    ),
                    {"day": date(2026, 10, 19)},
                )
                # A historical MSKU is retained in Sales, but SEM must hit M2 only.
                conn.execute(
                    text(
                        "insert into fact_walmart_sales_item_daily "
                        "(business_date_la,source_account_ref,store_id,item_id,msku,"
                        "allocation_status,sales_qty,order_count,sales_amount) "
                        "values (:day,:account,:store,:item,:msku,'direct',1,1,10)"
                    ),
                    {
                        "day": date(2026, 10, 19),
                        "account": "account-a",
                        "store": "store-a",
                        "item": "12345678902",
                        "msku": "M2-old",
                    },
                )

                items = [
                    (-1001, "store-a", "prior", "older", "12345678901", "9.00", 10),
                    (-1002, "store-a", "current", "latest-one", "12345678901", "4.00", 11),
                    (-1003, "store-a", "current", "latest-two", "12345678902", "3.00", 11),
                    (-1004, "store-b", "other", "other-store", "12345678903", "5.00", 11),
                ]
                for n, (id_, store, task, campaign, item, spend, hour) in enumerate(items):
                    conn.execute(
                        text(
                            "insert into legacy_mirror.raw_walmart_sem_csv "
                            "(id,task_id,row_index,csv_type,row_json,report_date,store_id,"
                            "raw_hash,created_at) values "
                            "(:id,:task,:row_no,'sem_daily',cast(:raw as jsonb),"
                            "'2026-10-19',:store,:hash,:created)"
                        ),
                        {
                            "id": id_,
                            "task": task,
                            "row_no": n,
                            "store": store,
                            "hash": f"{'a' * 63}{n}",
                            "created": datetime(2026, 10, 19, hour),
                            "raw": json.dumps(
                                {
                                    "Date": "2026-10-19",
                                    "Campaign ID": campaign,
                                    "Campaign Name": f"synthetic-{item}",
                                    "Spend": spend,
                                }
                            ),
                        },
                    )
                result = (
                    conn.execute(
                        text(query),
                        {
                            "account": "account-a",
                            "day": date(2026, 10, 19),
                            "blocked": json.dumps([{"aid": "888", "kind": "sp"}]),
                            "historical_sample_rule_version": (
                                "zero-total-provider-status-strict-triple-v3"
                            ),
                            "verified_sample_rule_version": "provider-verified-sample-v5",
                        },
                    )
                    .mappings()
                    .all()
                )
                assert [
                    (r["msku"], r["standard_spend"]) for r in result if r["standard_spend"]
                ] == [("M2", Decimal("19"))]
                amounts = {
                    (r["store_id"], r["item_id"], r["msku"]): Decimal(r["sem_spend"])
                    for r in result
                }
                assert amounts == {
                    ("store-a", "12345678901", "M1"): Decimal("4.00"),
                    ("store-a", "12345678902", "M2"): Decimal("3.00"),
                    ("store-a", "12345678902", "M2-old"): Decimal("0"),
                }
                assert sum(amounts.values()) == Decimal("7.00")
            finally:
                tx.rollback()
    finally:
        engine.dispose()


@pytest.mark.skipif(
    os.getenv("WALMART_ORDER_IDENTITY_DB_TESTS") != "1",
    reason="CI-only isolated PostgreSQL integration test",
)
def test_finance_sem_reserve_postgresql_replay_account_and_transaction_isolation() -> None:
    """Exercise reserve SQL against disposable PostgreSQL; roll back every fixture."""
    from sqlalchemy.orm import Session

    from app.modules.integration_sync.data_pages_finance_partial_isolation import (
        reserve_unallocated_sem_lines,
    )

    url = get_test_database_url(Settings())
    parsed = urlparse(
        url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql")
    )
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.path == "/walmart_order_identity_test"

    engine = create_engine(url, hide_parameters=True)
    day = date(2026, 10, 19)
    try:
        with engine.connect() as connection:
            outer = connection.begin()
            try:
                connection.exec_driver_sql(
                    "create temporary table dim_walmart_listings ("
                    "source_account_ref text,store_id text,item_id text,msku text)"
                )
                connection.exec_driver_sql(
                    "create temporary table dim_lingxing_stores ("
                    "source_account_ref text,store_id text)"
                )
                connection.exec_driver_sql(
                    "create temporary table biz_finance_unallocated_sem_lines ("
                    "id uuid primary key,source_account_ref text not null,"
                    "business_date_la date not null,store_id text not null,task_id text not null,"
                    "row_index integer not null,raw_hash text,"
                    "campaign_id text,candidate_item_id text,"
                    "spend_amount_usd numeric(18,4) not null,reason_code text not null,"
                    "status text not null,is_current boolean not null,owner_note text,"
                    "resolved_by text,resolved_at timestamptz,created_at timestamptz not null,"
                    "last_seen_at timestamptz not null,"
                    "unique(source_account_ref,business_date_la,store_id,task_id,row_index))"
                )
                connection.execute(
                    text(
                        "insert into dim_walmart_listings values "
                        "('account-a','store-a','12345678901','M1'),"
                        "('account-a','store-a','12345678902','M2-A'),"
                        "('account-a','store-a','12345678902','M2-B'),"
                        "('account-b','store-b','12345678903','M3')"
                    )
                )

                def add_raw(
                    row_id: int,
                    task: str,
                    row_index: int,
                    store: str,
                    spend: str,
                    campaign_id: str,
                    campaign_name: str,
                    created_hour: int,
                    report_day: date = day,
                ) -> None:
                    connection.execute(
                        text(
                            "insert into legacy_mirror.raw_walmart_sem_csv "
                            "(id,task_id,row_index,csv_type,row_json,report_date,"
                            "store_id,raw_hash,created_at) "
                            "values (:id,:task,:row_index,'sem_daily',cast(:raw as jsonb),"
                            ":report_day,:store,:hash,:created)"
                        ),
                        {
                            "id": row_id,
                            "task": task,
                            "row_index": row_index,
                            "store": store,
                            "report_day": report_day,
                            "hash": f"{row_id:064d}",
                            "created": datetime.combine(report_day, datetime.min.time()).replace(
                                hour=created_hour
                            ),
                            "raw": json.dumps(
                                {
                                    "Date": report_day.isoformat(),
                                    "Campaign ID": campaign_id,
                                    "Campaign Name": campaign_name,
                                    "Spend": spend,
                                }
                            ),
                        },
                    )

                add_raw(
                    -9101, "task-old", 0, "store-a", "99.00", "old-campaign", "old 12345678901", 1
                )
                add_raw(
                    -9102,
                    "task-latest",
                    0,
                    "store-a",
                    "4.00",
                    "resolved",
                    "resolved 12345678901",
                    2,
                )
                add_raw(
                    -9103,
                    "task-latest",
                    1,
                    "store-a",
                    "16.29",
                    "unresolved",
                    "campaign without an item identity",
                    2,
                )
                add_raw(
                    -9104,
                    "task-latest",
                    2,
                    "store-a",
                    "2.00",
                    "ambiguous",
                    "ambiguous 12345678902",
                    2,
                )
                add_raw(
                    -9105, "task-latest", 3, "store-a", "-1.00", "credit", "credit 12345678901", 2
                )
                add_raw(
                    -9106,
                    "task-other-account",
                    0,
                    "store-b",
                    "7.00",
                    "other",
                    "other 12345678903",
                    2,
                )

                with Session(bind=connection) as session:
                    reserved = reserve_unallocated_sem_lines(
                        session, source_account_ref="account-a", business_date=day
                    )
                    assert reserved == Decimal("17.29")
                    current = session.execute(
                        text(
                            "select count(*),sum(spend_amount_usd),"
                            "array_agg(reason_code order by row_index) "
                            "from biz_finance_unallocated_sem_lines where is_current=true"
                        )
                    ).one()
                    assert current[0] == 3
                    assert current[1] == Decimal("17.2900")
                    assert set(current[2]) == {
                        "ITEM_ID_UNRESOLVED",
                        "LISTING_IDENTITY_AMBIGUOUS",
                        "NEGATIVE_CREDIT_REVIEW",
                    }
                    assert (
                        session.execute(
                            text(
                                "select count(*) from biz_finance_unallocated_sem_lines "
                                "where store_id='store-b'"
                            )
                        ).scalar_one()
                        == 0
                    )

                    # Replaying the same task is idempotent.
                    assert reserve_unallocated_sem_lines(
                        session, source_account_ref="account-a", business_date=day
                    ) == Decimal("17.29")
                    assert (
                        session.execute(
                            text("select count(*) from biz_finance_unallocated_sem_lines")
                        ).scalar_one()
                        == 3
                    )

                    # A newer task supersedes current rows but preserves prior evidence.
                    add_raw(
                        -9107,
                        "task-newest",
                        0,
                        "store-a",
                        "5.00",
                        "new-unresolved",
                        "new task unresolved",
                        3,
                    )
                    assert reserve_unallocated_sem_lines(
                        session, source_account_ref="account-a", business_date=day
                    ) == Decimal("5.00")
                    assert session.execute(
                        text(
                            "select count(*),sum(spend_amount_usd) "
                            "from biz_finance_unallocated_sem_lines where is_current=true"
                        )
                    ).one() == (1, Decimal("5.0000"))
                    assert (
                        session.execute(
                            text("select count(*) from biz_finance_unallocated_sem_lines")
                        ).scalar_one()
                        == 4
                    )

                    # Roll back a separate business day without affecting the prior day.
                    nested = session.begin_nested()
                    next_day = date(2026, 10, 20)
                    add_raw(
                        -9108,
                        "task-next-day",
                        0,
                        "store-a",
                        "8.00",
                        "next-day",
                        "next day unresolved",
                        4,
                        report_day=next_day,
                    )
                    assert reserve_unallocated_sem_lines(
                        session, source_account_ref="account-a", business_date=next_day
                    ) == Decimal("8.00")
                    nested.rollback()
                    assert (
                        session.execute(
                            text(
                                "select count(*) from biz_finance_unallocated_sem_lines "
                                "where business_date_la=:day"
                            ),
                            {"day": next_day},
                        ).scalar_one()
                        == 0
                    )
                    assert session.execute(
                        text(
                            "select count(*),sum(spend_amount_usd) "
                            "from biz_finance_unallocated_sem_lines "
                            "where business_date_la=:day and is_current=true"
                        ),
                        {"day": day},
                    ).one() == (1, Decimal("5.0000"))
            finally:
                outer.rollback()
    finally:
        engine.dispose()


def test_disputed_sample_does_not_reduce_gross_mart_quantities_or_amounts() -> None:
    """MART SQL must preserve gross SaleStat facts when sample evidence conflicts."""
    source = textwrap.dedent(inspect.getsource(DataPagesRealSyncRunner._refresh_daily_sales_mart))
    tree = ast.parse(source)
    statements = [
        call.args[0].value
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "text"
        and call.args
        and isinstance(call.args[0], ast.Constant)
        and isinstance(call.args[0].value, str)
    ]
    mart_sql = next(
        statement
        for statement in statements
        if "insert into mart_daily_sales_item_day" in statement
    )
    assert "sample_checked as" in mart_sql
    assert (
        "case when coalesce(sample.sample_disputed,false) then coalesce(s.sales_qty,0)" in mart_sql
    )
    assert (
        "case when coalesce(sample.sample_disputed,false) then coalesce(s.sales_amount,0)"
        in mart_sql
    )
    assert "left join sample_checked sample" in mart_sql
    assert "case when coalesce(sample.sample_disputed,false) then null" in mart_sql


def test_sem_cutover_date_boundary() -> None:
    from app.modules.integration_sync.data_pages_sem_source import sem_source_mode

    assert sem_source_mode("primary", date(2026, 4, 30)) == "legacy"
    assert sem_source_mode("primary", date(2026, 5, 1)) == "history"
    assert sem_source_mode("primary", date(2026, 12, 7)) == "history"
    assert sem_source_mode("primary", date(2026, 12, 8)) == "official"
    assert sem_source_mode("unrelated", date(2026, 12, 8)) == "legacy"


@pytest.mark.skipif(
    os.getenv("WALMART_ORDER_IDENTITY_DB_TESTS") != "1",
    reason="CI-only isolated PostgreSQL integration test",
)
def test_sem_cutover_preserves_history_and_unverified_store_postgresql() -> None:
    from sqlalchemy.orm import Session

    from app.modules.integration_sync.data_pages_mart_invariants import DataPagesMartInvariantError
    from app.modules.integration_sync.data_pages_sem_source import (
        assert_sem_bookings,
        assert_sem_profit_rollup,
        load_sem_day_source,
        persist_sem_reserves,
    )

    url = get_test_database_url(Settings())
    parsed = urlparse(
        url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql")
    )
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.path == "/walmart_order_identity_test"
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as connection, connection.begin():
            ddl = (
                "create temporary table mart_daily_sales_item_day "
                "(source_account_ref text,business_date_la date,store_id text,item_id text,"
                "msku text,local_sku text,sem_ad_spend_amount numeric)",
                "create temporary table mart_order_profit_sku_day "
                "(source_account_ref text,business_date_la date,local_sku text,"
                "sem_ad_spend_amount numeric)",
                "create temporary table biz_finance_unallocated_sem_lines "
                "(source_account_ref text,business_date_la date,store_id text,task_id text,"
                "row_index int,raw_hash text,campaign_id text,candidate_item_id text,"
                "spend_amount_usd numeric,reason_code text,is_current boolean)",
                "create temporary table dim_walmart_listings "
                "(source_account_ref text,store_id text,item_id text,msku text)",
                "create temporary table ods_walmart_sem_report_requests "
                "(source_account_ref text,store_id text,request_id text,status text,"
                "row_count int,csv_sha256 text,data_start_date date,data_end_date date,"
                "requested_at timestamptz,finished_at timestamptz)",
                "create temporary table ods_walmart_sem_performance_daily "
                "(id text,source_account_ref text,store_id text,report_date date,"
                "item_id text,campaign_id text,row_hash text,ad_spend numeric,"
                "report_request_id text,missing_since timestamptz)",
            )
            for statement in ddl:
                connection.exec_driver_sql(statement)
            connection.exec_driver_sql(
                "insert into mart_daily_sales_item_day values "
                "('primary','2026-12-07','A','1','old-M','SKU',23268.71),"
                "('primary','2026-12-08','A','1','M','SKU',5),"
                "('primary','2026-12-08','B','2','M2','SKU2',8),"
                "('primary','2026-12-08','C','3','M3','SKU3',9)"
            )
            connection.exec_driver_sql(
                "insert into mart_order_profit_sku_day values "
                "('primary','2026-12-07','SKU',23268.71)"
            )
            connection.exec_driver_sql(
                "insert into dim_walmart_listings values ('primary','A','1','M')"
            )
            connection.exec_driver_sql(
                "insert into ods_walmart_sem_report_requests values "
                "('primary','A','r1','downloaded',1,'sha','2026-12-08','2026-12-08',"
                "'2026-12-11 00:00+00','2026-12-11 01:00+00'),"
                "('primary','C','r2','downloaded',1,'sha','2026-12-08','2026-12-09',"
                "'2026-12-11 00:00+00','2026-12-11 01:00+00'),"
                "('primary','B','r3','submitted',0,null,'2026-12-08','2026-12-08',"
                "'2026-12-11 00:00+00',null)"
            )
            connection.exec_driver_sql(
                "insert into ods_walmart_sem_performance_daily values "
                "('1','primary','A','2026-12-08','1','c1','h1',7,'r1',null),"
                "('2','other','A','2026-12-08','1','c1','h2',100,'r1',null)"
            )
            with Session(bind=connection) as session:
                historic = date(2026, 12, 7)
                history = load_sem_day_source(session, "primary", historic)
                assert history is not None
                assert history.booked == {("A", "1", "old-M"): Decimal("23268.71")}
                assert_sem_bookings(session, "primary", historic, history)
                assert_sem_profit_rollup(session, "primary", historic)
                assert persist_sem_reserves(session, "primary", historic, history) == 0

                # Restored production baseline: 23,253.34 booked plus 15.37
                # still unallocated. Include only current reserves of this account.
                for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
                    session.execute(
                        text(
                            f"update {table} set sem_ad_spend_amount=23253.34 "
                            "where business_date_la='2026-12-07'"
                        )
                    )
                session.execute(
                    text(
                        "insert into biz_finance_unallocated_sem_lines values "
                        "('primary','2026-12-07','A','old-1',0,'h1','c1',null,5.37,"
                        "'ITEM_ID_UNRESOLVED',true),"
                        "('primary','2026-12-06','A','old-2',0,'h2','c2',null,10,"
                        "'ITEM_ID_UNRESOLVED',true),"
                        "('primary','2026-12-07','A','inactive',0,'h3','c3',null,100,"
                        "'ITEM_ID_UNRESOLVED',false),"
                        "('other','2026-12-07','A','other',0,'h4','c4',null,100,"
                        "'ITEM_ID_UNRESOLVED',true)"
                    )
                )
                history = load_sem_day_source(session, "primary", historic)
                assert history is not None
                assert history.mode == "history"
                assert history.booked == {("A", "1", "old-M"): Decimal("23253.34")}
                assert history.retained_reserve_total == Decimal("5.37")
                assert history.expected == Decimal("23258.71")
                assert not history.needs_refresh
                assert_sem_bookings(session, "primary", historic, history)
                assert_sem_profit_rollup(session, "primary", historic)
                assert persist_sem_reserves(session, "primary", historic, history) == Decimal(
                    "5.37"
                )
                reserve_only_day = date(2026, 12, 6)
                reserve_only = load_sem_day_source(session, "primary", reserve_only_day)
                assert reserve_only is not None
                assert reserve_only.booked == {}
                assert reserve_only.expected == Decimal("10")
                assert persist_sem_reserves(
                    session, "primary", reserve_only_day, reserve_only
                ) == Decimal("10")
                assert session.execute(
                    text(
                        "select task_id,is_current,spend_amount_usd "
                        "from biz_finance_unallocated_sem_lines order by task_id"
                    )
                ).all() == [
                    ("inactive", False, Decimal("100")),
                    ("old-1", True, Decimal("5.37")),
                    ("old-2", True, Decimal("10")),
                    ("other", True, Decimal("100")),
                ]

                # Neither reserve loss nor same-total SKU reassignment is
                # permitted merely because history has unallocated expenses.
                session.execute(
                    text(
                        "update biz_finance_unallocated_sem_lines set is_current=false "
                        "where task_id='old-2'"
                    )
                )
                with pytest.raises(
                    DataPagesMartInvariantError, match="DATA_PAGES_SEM_HISTORY_BASELINE_MISMATCH"
                ):
                    load_sem_day_source(session, "primary", historic)
                session.execute(
                    text(
                        "update biz_finance_unallocated_sem_lines set is_current=true "
                        "where task_id='old-2'"
                    )
                )
                session.execute(
                    text(
                        "update mart_order_profit_sku_day set local_sku='wrong-sku' "
                        "where business_date_la='2026-12-07'"
                    )
                )
                with pytest.raises(
                    DataPagesMartInvariantError, match="DATA_PAGES_SEM_HISTORY_SKU_MISMATCH"
                ):
                    load_sem_day_source(session, "primary", historic)
                session.execute(
                    text(
                        "update mart_order_profit_sku_day set local_sku='SKU' "
                        "where business_date_la='2026-12-07'"
                    )
                )
                current = date(2026, 12, 8)
                official = load_sem_day_source(session, "primary", current)
                assert official is not None
                assert official.ready_stores == {"A"}
                assert official.booked == {
                    ("A", "1", "M"): Decimal("7"),
                    ("B", "2", "M2"): Decimal("8"),
                    ("C", "3", "M3"): Decimal("9"),
                }
                assert official.expected == Decimal("24")
                assert official.needs_refresh
                session.execute(
                    text(
                        "update mart_daily_sales_item_day set sem_ad_spend_amount=0 "
                        "where business_date_la='2026-12-07'"
                    )
                )
                with pytest.raises(
                    DataPagesMartInvariantError, match="DATA_PAGES_SEM_HISTORY_BASELINE_MISMATCH"
                ):
                    load_sem_day_source(session, "primary", historic)
    finally:
        engine.dispose()


def test_sem_only_profit_delta_preserves_other_costs_and_null_profit() -> None:
    from app.modules.integration_sync.data_pages_sem_publish import daily_sem_values

    row = {
        "sem_ad_spend_amount": Decimal("5"),
        "ad_spend_amount": Decimal("10"),
        "ad_ratio": Decimal("0.15"),
        "sales_amount": Decimal("100"),
        "purchase_cost_total_usd": Decimal("30"),
        "first_leg_cost_total_usd": Decimal("10"),
        "gross_profit_amount": Decimal("20"),
        "wfs_fee_total_amount": Decimal("15"),
    }
    values = daily_sem_values(row, Decimal("8"), datetime(2026, 12, 11))
    assert values["gross_profit_amount"] == Decimal("17")
    assert values["gross_margin"] == Decimal("0.17")
    assert values["roi"] == Decimal("0.425")
    assert values["ad_ratio"] == Decimal("0.18")
    assert "purchase_cost_total_usd" not in values
    assert "first_leg_cost_total_usd" not in values
    assert "wfs_fee_total_amount" not in values
    assert "ad_spend_amount" not in values
    row["gross_profit_amount"] = None
    values = daily_sem_values(row, Decimal("8"), datetime(2026, 12, 11))
    assert values["gross_profit_amount"] is None
    assert values["gross_margin"] is None
    assert values["roi"] is None


@pytest.mark.skipif(
    os.getenv("WALMART_ORDER_IDENTITY_DB_TESTS") != "1",
    reason="CI-only isolated PostgreSQL integration test",
)
def test_sem_publication_real_postgresql_preserves_costs_and_rolls_back() -> None:
    from sqlalchemy.orm import Session

    from app.modules.integration_sync.data_pages_mart_invariants import (
        DAILY_TABLE,
        DataPagesMartInvariantError,
        snapshot_automatic_marts,
    )
    from app.modules.integration_sync.data_pages_sem_publish import DAILY_CHANGES, ORDER_CHANGES
    from app.modules.integration_sync.data_pages_sem_source import refresh_official_sem_day

    url = get_test_database_url(Settings())
    parsed = urlparse(
        url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql")
    )
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.path == "/walmart_order_identity_test"
    engine = create_engine(url, hide_parameters=True)
    day = date(2026, 12, 14)
    account = "primary"
    now = datetime(2026, 12, 17)
    try:
        with engine.connect() as connection, connection.begin():
            for name in (
                "mart_daily_sales_item_day",
                "mart_order_profit_sku_day",
                "biz_finance_unallocated_sem_lines",
                "biz_finance_sample_disputes",
            ):
                connection.exec_driver_sql(
                    f"create temporary table {name} (like public.{name} including all)"
                )
            for name in (
                "dim_walmart_listings",
                "fact_walmart_ad_item_sp_daily",
                "fact_walmart_sales_item_daily",
                "fact_walmart_sample_order_items",
                "fact_walmart_listing_inventory_daily",
                "fact_walmart_wfs_fee_actual",
                "after_sales_refund_items",
            ):
                connection.exec_driver_sql(
                    f"create temporary table {name} as select * from public.{name} where false"
                )
            connection.exec_driver_sql(
                "create temporary table ods_walmart_sem_report_requests "
                "(source_account_ref text,store_id text,request_id text,status text,"
                "row_count int,csv_sha256 text,data_start_date date,data_end_date date,"
                "requested_at timestamptz,finished_at timestamptz)"
            )
            connection.exec_driver_sql(
                "create temporary table ods_walmart_sem_performance_daily "
                "(id text,source_account_ref text,store_id text,report_date date,"
                "item_id text,campaign_id text,row_hash text,ad_spend numeric,"
                "report_request_id text,missing_since timestamptz)"
            )
            connection.exec_driver_sql(
                "insert into dim_walmart_listings "
                "(source_account_ref,store_id,item_id,msku,local_sku,platform_code) values "
                "('primary','SEM_TEST','1','M1','SEM_TEST_SKU1','walmart'),"
                "('primary','SEM_TEST','2','M2','SEM_TEST_SKU2','walmart'),"
                "('primary','SEM_TEST','3','M3','SEM_TEST_SKU3','walmart'),"
                "('primary','SEM_TEST','4','M4','SEM_TEST_SKU4','walmart')"
            )
            connection.exec_driver_sql(
                "insert into ods_walmart_sem_report_requests values "
                "('primary','SEM_TEST','r1','downloaded',4,'sha','2026-12-14','2026-12-14',"
                "'2026-12-17 00:00+00','2026-12-17 01:00+00')"
            )
            connection.exec_driver_sql(
                "insert into ods_walmart_sem_performance_daily values "
                "('1','primary','SEM_TEST','2026-12-14','1','c1','h1',8,'r1',null),"
                "('2','primary','SEM_TEST','2026-12-14','2','c1','h2',6,'r1',null),"
                "('3','primary','SEM_TEST','2026-12-14','3','c1','h3',2,'r1',null),"
                "('9','primary','SEM_TEST','2026-12-14','9','c1','h9',4,'r1',null)"
            )
            with Session(bind=connection) as session:
                for item, spend, profit in (
                    ("1", Decimal("5"), Decimal("20")),
                    ("2", Decimal("2"), None),
                ):
                    session.execute(
                        DAILY_TABLE.insert().values(
                            source_account_ref=account,
                            business_date_la=day,
                            platform_code="walmart",
                            store_id="SEM_TEST",
                            item_id=item,
                            msku=f"M{item}",
                            local_sku=f"SEM_TEST_SKU{item}",
                            sales_qty=1,
                            sales_amount=100,
                            gross_sales_qty=1,
                            gross_sales_amount=100,
                            order_count=1,
                            gross_order_count=1,
                            return_qty=0,
                            refund_amount=0,
                            commission_fee_amount=15,
                            ad_spend_amount=10,
                            sem_ad_spend_amount=spend,
                            ad_ratio=Decimal("0.15"),
                            purchase_cost_total_usd=30,
                            first_leg_cost_total_usd=10,
                            wfs_fee_total_amount=15,
                            storage_fee_total_amount=5,
                            gross_profit_amount=profit,
                            cost_status="complete" if profit is not None else "partial",
                            calc_version="fixture",
                            calculated_at=now,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                runner = DataPagesRealSyncRunner(
                    session=session,
                    client=None,
                    source_account_ref=account,
                    business_date=day,
                    page_size=100,
                    campaign_type="SP",
                    max_advertisers=20,
                )
                runner._refresh_order_profit_mart()
                before = snapshot_automatic_marts(session, account, day)
                assert refresh_official_sem_day(session, account, day, lambda: None) == 3
                after = snapshot_automatic_marts(session, account, day)
                daily = {row["item_id"]: row for row in after.daily.rows}
                orders = {row["local_sku"]: row for row in after.order_profit.rows}
                assert set(daily) == {"1", "2", "3"}
                assert daily["1"]["sem_ad_spend_amount"] == Decimal("8")
                assert daily["1"]["gross_profit_amount"] == Decimal("17")
                assert daily["2"]["sem_ad_spend_amount"] == Decimal("6")
                assert daily["2"]["gross_profit_amount"] is None
                assert daily["3"]["sem_ad_spend_amount"] == Decimal("2")
                assert daily["3"]["sales_amount"] == 0
                assert orders["SEM_TEST_SKU1"]["gross_profit_amount"] == Decimal("17")
                assert orders["SEM_TEST_SKU2"]["gross_profit_amount"] is None
                assert orders["SEM_TEST_SKU3"]["sem_ad_spend_amount"] == Decimal("2")
                for row in before.daily.rows:
                    assert {k: v for k, v in row.items() if k not in DAILY_CHANGES} == {
                        k: v for k, v in daily[row["item_id"]].items() if k not in DAILY_CHANGES
                    }
                for row in before.order_profit.rows:
                    assert {k: v for k, v in row.items() if k not in ORDER_CHANGES} == {
                        k: v for k, v in orders[row["local_sku"]].items() if k not in ORDER_CHANGES
                    }
                reserve = session.execute(
                    text(
                        "select sum(spend_amount_usd) from biz_finance_unallocated_sem_lines "
                        "where is_current=true"
                    )
                ).scalar_one()
                assert reserve == Decimal("4")
                assert refresh_official_sem_day(session, account, day, lambda: None) == 0
                assert snapshot_automatic_marts(session, account, day) == after

                # A missing MART row with real SP expense must not be created
                # by SEM. The caller's savepoint rolls back the entire attempt.
                session.execute(
                    text(
                        "insert into ods_walmart_sem_performance_daily values "
                        "('4','primary','SEM_TEST','2026-12-14','4','c1','h4',3,'r1',null)"
                    )
                )
                session.execute(
                    text(
                        "insert into fact_walmart_ad_item_sp_daily "
                        "(source_account_ref,business_date_la,store_id,item_id,msku,"
                        "ad_spend_amount) "
                        "values ('primary','2026-12-14','SEM_TEST','4','M4',5)"
                    )
                )
                with (
                    pytest.raises(
                        DataPagesMartInvariantError, match="DATA_PAGES_SEM_NEW_ROW_NON_SEM_FACT"
                    ),
                    session.begin_nested(),
                ):
                    refresh_official_sem_day(session, account, day, lambda: None)
                assert snapshot_automatic_marts(session, account, day) == after
    finally:
        engine.dispose()


@pytest.mark.skipif(
    os.getenv("WALMART_ORDER_IDENTITY_DB_TESTS") != "1",
    reason="CI-only isolated PostgreSQL integration test",
)
@pytest.mark.parametrize("reviewed_status", ["resolved", "dismissed"])
def test_official_sem_reserve_preserves_review_on_replay_postgresql(
    reviewed_status: str,
) -> None:
    from sqlalchemy.orm import Session

    from app.modules.integration_sync.data_pages_sem_source import (
        SemDaySource,
        persist_sem_reserves,
    )

    url = get_test_database_url(Settings())
    parsed = urlparse(
        url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql")
    )
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    assert parsed.path == "/walmart_order_identity_test"
    engine = create_engine(url, hide_parameters=True)
    day = date(2026, 12, 14)
    try:
        with engine.connect() as connection, connection.begin():
            connection.exec_driver_sql(
                "create temporary table biz_finance_unallocated_sem_lines "
                "(like public.biz_finance_unallocated_sem_lines including all)"
            )
            with Session(bind=connection) as session:
                source = SemDaySource(
                    mode="official",
                    booked={},
                    ready_stores={"store-a"},
                    reserves=[
                        {
                            "store_id": "store-a",
                            "task_id": "official:row-a",
                            "row_index": 0,
                            "raw_hash": "hash-original",
                            "campaign_id": "campaign-a",
                            "candidate_item_id": None,
                            "spend_amount_usd": Decimal("10"),
                            "reason_code": "LISTING_NOT_FOUND",
                        }
                    ],
                    retained_reserve_total=Decimal(0),
                    needs_refresh=True,
                )

                def reviewed_row() -> dict[str, object]:
                    return dict(
                        session.execute(
                            text(
                                "select id,status,owner_note,resolved_by,resolved_at,"
                                "is_current,raw_hash,spend_amount_usd "
                                "from biz_finance_unallocated_sem_lines"
                            )
                        )
                        .mappings()
                        .one()
                    )

                def mark_reviewed() -> None:
                    session.execute(
                        text(
                            "update biz_finance_unallocated_sem_lines set status=:status,"
                            "owner_note='reviewed by finance',resolved_by='reviewer',"
                            "resolved_at='2026-12-17 00:00+00'"
                        ),
                        {"status": reviewed_status},
                    )

                assert persist_sem_reserves(session, "primary", day, source) == Decimal("10")
                assert reviewed_row()["status"] == "pending"
                mark_reviewed()
                before = reviewed_row()
                assert persist_sem_reserves(session, "primary", day, source) == Decimal("10")
                assert reviewed_row() == before

                # Clicks, impressions and sales can change the full row hash
                # without changing the expense or the attribution exception.
                source.reserves[0]["raw_hash"] = "hash-traffic-correction"
                assert persist_sem_reserves(session, "primary", day, source) == Decimal("10")
                assert reviewed_row() == {**before, "raw_hash": "hash-traffic-correction"}

                # Inactive evidence remains auditable; the identical expense
                # returning must not silently undo the financial review.
                saved = source.reserves
                source.reserves = []
                assert persist_sem_reserves(session, "primary", day, source) == 0
                assert reviewed_row()["is_current"] is False
                assert reviewed_row()["status"] == reviewed_status
                source.reserves = saved
                assert persist_sem_reserves(session, "primary", day, source) == Decimal("10")
                assert reviewed_row()["status"] == reviewed_status
                assert reviewed_row()["is_current"] is True

                # Each independent financial change reopens the reviewed row.
                for field, value in (
                    ("spend_amount_usd", Decimal("15")),
                    ("candidate_item_id", "12345678901"),
                    ("campaign_id", "campaign-b"),
                    ("reason_code", "LISTING_IDENTITY_AMBIGUOUS"),
                ):
                    mark_reviewed()
                    source.reserves[0][field] = value
                    assert persist_sem_reserves(session, "primary", day, source) == Decimal("15")
                    reopened = reviewed_row()
                    assert reopened["status"] == "pending"
                    assert reopened["id"] == before["id"]
                    assert reopened["is_current"] is True
                    assert reopened["owner_note"] == before["owner_note"]
                    assert reopened["resolved_by"] == before["resolved_by"]
                    assert reopened["resolved_at"] == before["resolved_at"]
    finally:
        engine.dispose()
