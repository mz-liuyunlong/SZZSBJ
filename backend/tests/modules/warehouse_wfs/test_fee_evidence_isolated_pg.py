"""Opt-in integration test; only a private, disposable PG instance."""

import json
import os
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import URL, create_engine, text
from sqlalchemy.orm import Session

from app.modules.warehouse_wfs.evidence_repository import WfsEvidenceRepository
from app.modules.warehouse_wfs.evidence_schemas import EvidencePage, EvidenceQuery, FeeEvidenceQuery


@pytest.fixture
def isolated_session() -> Iterator[Session]:
    socket = os.environ.get("WFS_EVIDENCE_TEST_SOCKET")
    loopback = os.getenv("WFS_TEST_CLUSTER")
    if loopback:
        from ._private_pg import private_engine

        engine = private_engine()
    else:
        if not socket:
            pytest.skip("private WFS evidence PostgreSQL fixture not started")
        path = Path(socket).resolve()
        assert path.parent.name.startswith("szzsbj-wfs-evidence.") and path.name == "socket"
        assert path.parent.parent == Path("/tmp").resolve()
        assert path.is_dir()
        engine = create_engine(
            URL.create(
                "postgresql+psycopg",
                username="fixture",
                database="postgres",
                query={"host": str(path), "port": "55467"},
            )
        )
    with Session(engine) as session:
        assert session.execute(text("SELECT current_user")).scalar_one() == "fixture"
        for ddl in [
            """CREATE TEMP TABLE fact_walmart_wfs_fee_actual (
                id uuid, source_account_ref text, store_id text, item_id text, msku text,
                platform_order_no text, sales_num numeric, actual_fee_amount numeric,
                currency_code text, settlement_date date, business_date_la date,
                source_observed_at timestamptz, created_at timestamptz,
                collection_id uuid, source_raw_request_ref_id uuid, source_type text)""",
            """CREATE TEMP TABLE dim_walmart_listings (source_account_ref text,
                store_id text,item_id text,msku text,local_sku text,store_name text)""",
            """CREATE TEMP TABLE fact_walmart_order_items (source_account_ref text,
                store_id text,item_id text,msku text,platform_order_no text,source_order_id text,
                quantity numeric,business_date_la date,is_identity_current boolean)""",
            (
                "CREATE TEMP TABLE mart_daily_sales_item_day (source_account_ref text,\n"
                "                store_id text,item_id text,msku text,business_date_la date,\n"
                "                wfs_fee_expected_unit_amount numeric,"
                "wfs_low_price_surcharge_amount numeric DEFAULT 0,\n"
                "                cost_quantity numeric DEFAULT 2)"
            ),
            """CREATE TEMP TABLE gov_wfs_settlement_collections (id uuid,source_account_ref text,
                store_id text,collection_status text,wfs_scope_status text)""",
            """CREATE TEMP TABLE gov_integration_sync_runs (id uuid,source_account_ref text,
                interface_key text,provider text)""",
            ("CREATE TEMP TABLE ods_api_raw_blobs (id uuid,payload_json jsonb,storage_mode text)"),
            """CREATE TEMP TABLE ods_api_raw_request_refs (id uuid,run_id uuid,raw_blob_id uuid,
                request_safe_params jsonb,received_at timestamptz,is_success boolean,
                response_count int,http_status int,provider_code text)""",
        ]:
            session.execute(text(ddl))
        yield session
        session.rollback()
    engine.dispose()


def test_real_postgresql_scoped_snapshot_and_raw_queries(isolated_session: Session) -> None:
    session = isolated_session
    collection, raw, run, blob = (uuid4() for _ in range(4))
    other_raw, other_run = uuid4(), uuid4()
    session.execute(
        text("""INSERT INTO dim_walmart_listings VALUES
        ('primary','store','item','msku','SKU','Test store')""")
    )
    session.execute(
        text("""INSERT INTO fact_walmart_order_items VALUES
        ('primary','store','item','msku','order-a','source-a',2,'2026-11-17',true),
        ('primary','store','item','msku','order-b','source-b',1,'2026-11-22',true)""")
    )
    session.execute(
        text("""INSERT INTO mart_daily_sales_item_day VALUES
        ('primary','store','item','msku','2026-11-17',4.95),
        ('primary','store','item','msku','2026-11-22',4.95)""")
    )
    session.execute(
        text("""INSERT INTO gov_wfs_settlement_collections VALUES
        (:id,'primary','store','verified','verified_wfs')"""),
        {"id": collection},
    )
    for account, order, qty, fee, settlement, timestamp in [
        ("primary", "order-a", 2, "22.28", "2026-11-20", "2026-12-10"),
        ("primary", "order-a", 2, "22.28", "2026-11-20", "2026-12-15"),
        ("primary", "order-b", 1, "4.46", "2026-11-23", "2026-12-10"),
        ("primary", "order-b", 1, "6.46", "2026-11-23", "2026-12-15"),
        ("other", "order-a", 2, "500.00", "2026-11-20", "2026-12-15"),
    ]:
        session.execute(
            text("""INSERT INTO fact_walmart_wfs_fee_actual VALUES
            (:id,:account,'store','item','msku',:order,:qty,:fee,'USD',
             CAST(:settlement AS date),CAST(:settlement AS date),
             CAST(:timestamp AS timestamptz),CAST(:timestamp AS timestamptz),
             :collection,:raw,'lingxing_profit_order_v2')"""),
            {
                "id": uuid4(),
                "account": account,
                "order": order,
                "qty": qty,
                "fee": fee,
                "settlement": settlement,
                "timestamp": timestamp,
                "collection": collection,
                "raw": raw,
            },
        )
    for rid, account in [(run, "primary"), (other_run, "other")]:
        session.execute(
            text("""INSERT INTO gov_integration_sync_runs VALUES
            (:id,:account,'wfsProfitOrder','lingxing')"""),
            {"id": rid, "account": account},
        )
    payload = {
        "data": {
            "dataList": [
                {
                    "uniqueId": "txn-a",
                    "storeId": "store",
                    "msku": "msku",
                    "platformOrderNo": "order-a",
                    "settlementTime": "2026-11-20",
                    "profitItems": {"walmartWfsDeliveryFee": -22.28},
                }
            ]
        }
    }
    session.execute(
        text("""INSERT INTO ods_api_raw_blobs VALUES
        (:id,CAST(:payload AS jsonb),'database')"""),
        {"id": blob, "payload": json.dumps(payload)},
    )
    for ref, rid in [(raw, run), (other_raw, other_run)]:
        session.execute(
            text("""INSERT INTO ods_api_raw_request_refs VALUES
            (:id,:run,:blob,CAST(:params AS jsonb),
             '2026-12-15',true,1,200,'0')"""),
            {
                "id": ref,
                "run": rid,
                "blob": blob,
                "params": json.dumps({"store_id": "store", "page_no": 1}),
            },
        )
    repository = WfsEvidenceRepository(session)
    accounts = frozenset({"primary"})
    rows, total = repository.fees(FeeEvidenceQuery(), accounts)
    assert total == 2
    by_order = {row["platform_order_no"]: row for row in rows}
    a, b = by_order["order-a"], by_order["order-b"]
    assert str(a["actual_fee_amount"]) == "22.28" and a["snapshot_count"] == 2
    assert str(a["sale_date"]) == "2026-11-17" and str(a["stored_expected_total"]) == "9.90"
    assert a["match_status"] == "matched_candidate"
    assert b["match_status"] == "snapshot_conflict" and b["candidate_fee_difference"] is None
    session.execute(text("UPDATE mart_daily_sales_item_day SET wfs_low_price_surcharge_amount=2"))
    # A legacy projection lacks both totals. It cannot prove a second dollar is due.
    narrow, _ = repository.fees(FeeEvidenceQuery(keyword="order-a"), accounts)
    assert narrow[0]["candidate_fee_difference"] is None
    session.execute(
        text("""ALTER TABLE pg_temp.mart_daily_sales_item_day
        ADD COLUMN wfs_fee_expected_total_amount numeric,
        ADD COLUMN wfs_fee_total_amount numeric,
        ADD COLUMN wfs_fee_actual_total_amount numeric,
        ADD COLUMN wfs_fee_source text,
        ADD COLUMN source_lineage_json jsonb""")
    )
    session.execute(
        text("""UPDATE pg_temp.mart_daily_sales_item_day SET
        wfs_fee_source='product_management',
        wfs_fee_expected_total_amount=9.90, wfs_fee_total_amount=11.90
        WHERE business_date_la='2026-11-17'""")
    )
    updated, _ = repository.fees(FeeEvidenceQuery(keyword="order-a"), accounts)
    assert str(updated[0]["candidate_fee_difference"]) == "10.38"
    assert str(updated[0]["stored_expected_total"]) == "11.90"
    # Legacy unit price already includes the surcharge. Keep exactly the same total.
    session.execute(
        text("""UPDATE pg_temp.mart_daily_sales_item_day
        SET wfs_fee_expected_unit_amount=5.95 WHERE business_date_la='2026-11-17'""")
    )
    legacy, _ = repository.fees(FeeEvidenceQuery(keyword="order-a"), accounts)
    assert legacy[0]["stored_expected_total"] == updated[0]["stored_expected_total"]
    assert legacy[0]["candidate_fee_difference"] == updated[0]["candidate_fee_difference"]
    session.execute(
        text("""UPDATE pg_temp.mart_daily_sales_item_day
        SET wfs_fee_total_amount=12.90 WHERE business_date_la='2026-11-17'""")
    )
    broken, _ = repository.fees(FeeEvidenceQuery(keyword="order-a"), accounts)
    assert broken[0]["candidate_fee_difference"] is None
    session.execute(
        text("""UPDATE pg_temp.mart_daily_sales_item_day
        SET wfs_fee_expected_unit_amount=4.95, wfs_fee_total_amount=11.90
        WHERE business_date_la='2026-11-17'""")
    )
    session.execute(text("UPDATE gov_wfs_settlement_collections SET wfs_scope_status='unverified'"))
    invalid, _ = repository.fees(FeeEvidenceQuery(keyword="order-a"), accounts)
    assert invalid[0]["candidate_fee_difference"] is None
    result = repository.snapshots(a["id"], EvidencePage(), accounts)
    assert result is not None and result[1] == 2
    rows, total = repository.fees(
        FeeEvidenceQuery(keyword="SKU", sale_start=date(2026, 11, 17), sale_end=date(2026, 11, 17)),
        accounts,
    )
    assert total == 1 and rows[0]["platform_order_no"] == "order-a"
    pages, total = repository.raw_pages(EvidenceQuery(keyword="order-a"), accounts)
    assert total == 1 and pages[0]["id"] == raw
    detail = repository.raw_detail(raw, accounts)
    assert detail is not None and detail["payload"] == payload
    assert repository.raw_detail(other_raw, accounts) is None

    # The raw transaction listing expands arrays across requests, not pages.
    rows, total = repository.raw_transactions(EvidenceQuery(), accounts)
    assert total == 1 and rows[0]["request_id"] == raw
    assert json.loads(rows[0]["raw_json"])["uniqueId"] == "txn-a"
    extra_ref, extra_blob = uuid4(), uuid4()
    extra_payload = {
        "data": {
            "dataList": [
                {
                    "uniqueId": "txn-b",
                    "localSku": "OLD-123",
                    "storeId": "store",
                    "msku": "msku",
                    "platformOrderNo": "order-b",
                    "settlementTime": "2026-12-01",
                    "profitItems": {"walmartWfsDeliveryFee": -4.46, "extraField": 7},
                },
                {
                    "uniqueId": "txn-c",
                    "storeId": "store",
                    "msku": "msku",
                    "platformOrderNo": "order-c",
                    "settlementTime": "2026-12-02",
                    "transactionType": "销售",
                    "profitItems": {"commonSalesVolume": 2},
                },
            ]
        }
    }
    session.execute(
        text("INSERT INTO ods_api_raw_blobs VALUES (:id,CAST(:payload AS jsonb),'database')"),
        {"id": extra_blob, "payload": json.dumps(extra_payload)},
    )
    session.execute(
        text("""INSERT INTO ods_api_raw_request_refs VALUES
        (:id,:run,:blob,CAST(:params AS jsonb),'2026-12-16',true,2,200,'0')"""),
        {
            "id": extra_ref,
            "run": run,
            "blob": extra_blob,
            "params": json.dumps({"store_id": "store", "page_no": 2}),
        },
    )
    rows, total = repository.raw_transactions(EvidenceQuery(page_size=1), accounts)
    assert total == 3 and len(rows) == 1 and rows[0]["ordinal"] == 1
    rows, total = repository.raw_transactions(EvidenceQuery(page=2, page_size=1), accounts)
    assert total == 3 and json.loads(rows[0]["raw_json"])["uniqueId"] == "txn-c"
    rows, total = repository.raw_transactions(EvidenceQuery(keyword="OLD-123"), accounts)
    assert total == 1 and json.loads(rows[0]["raw_json"])["uniqueId"] == "txn-b"
    rows, total = repository.raw_transactions(EvidenceQuery(keyword="order-b"), accounts)
    assert total == 1 and json.loads(rows[0]["raw_json"])["profitItems"]["extraField"] == 7
    rows, total = repository.raw_transactions(
        EvidenceQuery(settlement_start=date(2026, 12, 1)), accounts
    )
    assert total == 2
    rows, total = repository.raw_transactions(EvidenceQuery(page=4, page_size=1), accounts)
    assert total == 3 and not rows


def test_protected_wfs_history(isolated_session, monkeypatch):
    from app.modules.base_data_linkage import release_policy as policy

    monkeypatch.setattr(policy, "allow_wfs_period_write", lambda: True)
    from decimal import Decimal as D
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.modules.warehouse_wfs.fee_detection import ResolvedOrderFeeSample, ResolvedWfsFee
    from app.modules.warehouse_wfs.operating_rates import (
        active_rates,
        matched_orders,
        observe,
        protected_cost,
    )

    s = isolated_session
    # Disposable schema on the private fixture only.
    schema = "isolated_" + uuid4().hex
    s.execute(text(f"CREATE SCHEMA {schema}"))
    s.execute(text(f"SET LOCAL search_path TO {schema}"))
    s.execute(text("CREATE TABLE ops_wfs_fee_detection_evidence (id uuid primary key)"))
    root = Path.cwd() / "alembic/versions"
    if not root.exists():
        root = Path(__file__).resolve().parents[3] / "alembic/versions"
    with Operations.context(MigrationContext.configure(s.connection())):
        run_path(str(next(root.glob("20261226_0152_base_data_linkage.py"))))["upgrade"]()
        migration = run_path(str(next(root.glob("20261226_0153_wfs_operating_rates.py"))))
        migration["upgrade"]()
        migration["downgrade"]()
        migration["upgrade"]()
    collection = uuid4()
    key = ("shop", "item", "sku")

    def day(n):
        return date(2026, 12, n)

    def rate(n):
        return active_rates(s, "a", day(n)).get(key)

    s.execute(
        text(
            "ALTER TABLE pg_temp.fact_walmart_order_items ADD COLUMN IF NOT EXISTS "
            "reference_no text"
        )
    )
    s.execute(
        text(
            "CREATE TEMP TABLE fact_settlement_order_lines(\n"
            "        source_account_ref text, store_id text, item_id text, msku text,\n"
            "        purchase_order_no text, period_key text, quantity numeric, is_current "
            "boolean,\n"
            "        line_kind text, fulfillment_type text,\n"
            "        platform_order_no text GENERATED ALWAYS AS ('buyer-' || "
            "purchase_order_no) STORED) ON COMMIT DROP"
        )
    )
    _wfs_refund_tables(s)

    def save(n, fee, standard="3.45"):
        order = "o" + str(n)
        s.execute(
            text("""INSERT INTO fact_settlement_order_lines VALUES
            ('a','shop','item','sku',:n,:p,2,true,'sale','wfs')"""),
            dict(n=order, p="period-" + str(n)),
        )
        s.execute(
            text("""UPDATE pg_temp.fact_settlement_order_lines
            SET wfs_fulfillment_fee_usd=:amt WHERE purchase_order_no=:po"""),
            dict(amt=-2 * D(fee), po=order),
        )
        evidence = uuid4()
        s.execute(text("INSERT INTO ops_wfs_fee_detection_evidence VALUES (:id)"), {"id": evidence})
        s.execute(
            text("""INSERT INTO fact_walmart_order_items VALUES
            ('a','shop','item','sku',:order,:order,2,:day,true)"""),
            dict(order=order, day=day(n)),
        )
        s.execute(
            text(
                "UPDATE pg_temp.fact_walmart_order_items SET reference_no='buyer-' || "
                "platform_order_no WHERE reference_no IS NULL"
            )
        )
        s.execute(
            text("""INSERT INTO fact_walmart_wfs_fee_actual VALUES
            (:id,'a','shop','item','sku',:order,2,:total,'USD',:d,:d,now(),now(),:c,
             NULL,'lingxing_profit_order_v2')"""),
            dict(id=uuid4(), order=order, total=2 * D(fee), d=day(25), c=collection),
        )
        sample = ResolvedOrderFeeSample(order, D(fee), D(2), day(25), D("9.99"))
        actual = ResolvedWfsFee(
            "a", "shop", "sku", D(fee), D(2), 1, 1, 0, (sample,), day(25), "verified_wfs"
        )
        args = dict(
            actual=actual,
            item="item",
            standard=D(standard),
            standard_item=True,
            evidence=evidence,
            orders=matched_orders(s, "a", "shop", collection),
            as_of=day(26),
        )
        assert observe(s, **args) == 1
        assert observe(s, **args) == 0

    save(5, "6.45")
    assert rate(4) is None and rate(30) == D("5.45")
    save(18, "4.45")
    save(12, "7.45")
    save(8, "6.45", "5.45")
    assert rate(5) == rate(7) == D("5.45")
    # On day 8 the standard caught up with the unchanged net fee.
    assert rate(8) is None and rate(11) is None
    assert rate(12) == rate(17) == D("6.45")
    assert rate(18) is None and rate(30) is None
    assert not active_rates(s, "another", day(6))
    assert set(active_rates(s, "a", day(6))) == {key}
    assert protected_cost(rate(6), D(100), D(0)) == (D("5.45"), D("545"))
    assert protected_cost(rate(6), D(2), D(2)) == (D("6.45"), D("12.90"))
    assert s.scalar(text("SELECT count(*) FROM gov_base_data_change_intents")) == 4
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError, match="WFS_RATE_HISTORY_IMMUTABLE"), s.begin_nested():
        s.execute(text("DELETE FROM ops_wfs_operating_rates"))
    assert rate(6) == D("5.45")
    with Session(s.get_bind()) as peer:
        lock = text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))")
        assert not peer.scalar(lock, {"key": "data-pages-sem-mart:a"})
        assert peer.scalar(lock, {"key": "data-pages-sem-mart:b"})

    from app.modules.warehouse_wfs.operating_rates import confirmed_nonstandard, save_batch

    proof = uuid4()
    s.execute(text("INSERT INTO ops_wfs_fee_detection_evidence VALUES (:id)"), {"id": proof})
    rec = dict(
        item="item",
        sku="sku",
        sale_date=day(21).isoformat(),
        value="7",
        standard="3",
        evidence=str(proof),
        low_price_applicable=False,
    )
    assert save_batch(s, "a", "shop", [rec]) == 1
    assert confirmed_nonstandard(active_rates(s, "a", day(22)), key)
    assert not confirmed_nonstandard(active_rates(s, "a", day(12)), key)


def test_transactional_capture_and_future_boundary(isolated_session):
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.modules.base_data_linkage.plan import enqueue_rule_boundaries

    session = isolated_session
    root = Path.cwd() / "alembic/versions"
    if not root.exists():
        root = Path(__file__).resolve().parents[3] / "alembic/versions"
    migration = run_path(str(next(root.glob("20261226_0155_base_data_capture.py"))))
    session.execute(text("SET LOCAL search_path=public"))
    with Operations.context(MigrationContext.configure(session.connection())):
        foundation = run_path(str(next(root.glob("20261226_0152_base_data_linkage.py"))))
        foundation["upgrade"]()
        for name in migration["SOURCES"]:
            session.execute(
                text(f"""CREATE TABLE public.{name} (
                id uuid primary key, source_account_ref text, rule_key text, is_active boolean,
                effective_from timestamptz, effective_to timestamptz, store_id text,
                item_id text, msku text, local_sku text)""")
            )
        migration["upgrade"]()
        session.execute(
            text("""ALTER TABLE public.dim_walmart_listings
            ENABLE TRIGGER trg_base_data_capture""")
        )
        insert = text("""INSERT INTO public.dim_walmart_listings
            (id,source_account_ref,store_id,item_id,msku,local_sku)
            VALUES(gen_random_uuid(),'a','shop','item','sku','a1')""")
        count = text("SELECT count(*) FROM gov_base_data_change_intents")
        savepoint = session.begin_nested()
        session.execute(insert)
        assert session.scalar(count) == 1
        savepoint.rollback()
        assert session.scalar(count) == 0
        session.execute(insert)
        session.execute(text("UPDATE public.dim_walmart_listings SET local_sku='a2'"))
        assert session.scalar(count) == 2
        session.execute(
            text("""INSERT INTO ref_product_pricing_rule_versions
            (id,source_account_ref,rule_key,is_active,effective_from)
            VALUES(gen_random_uuid(),'a','product_management',true,now()+interval '1 day')""")
        )
        enqueue_rule_boundaries(session, "a")
        assert session.scalar(count) == 2
        session.execute(text("UPDATE ref_product_pricing_rule_versions SET effective_from=now()"))
        for _ in range(2):
            enqueue_rule_boundaries(session, "a")
        assert session.scalar(count) == 3
        session.execute(
            text("""ALTER TABLE public.ref_store_commission_rule_versions
            ADD COLUMN platform_code text, ADD COLUMN rule_scope text,
            ADD COLUMN price_min_amount numeric, ADD COLUMN price_max_amount numeric""")
        )
        session.execute(
            text("""ALTER TABLE public.ref_store_commission_rule_versions
            ENABLE TRIGGER trg_base_data_capture""")
        )
        session.execute(
            text("""INSERT INTO public.ref_store_commission_rule_versions
            (id,source_account_ref,platform_code,store_id,rule_scope,price_min_amount,
             price_max_amount,effective_from,effective_to,is_active)
            VALUES(gen_random_uuid(),'a','walmart','s','price_range',9,10,
                   '2026-10-01','2026-10-04',true)""")
        )
        session.execute(
            text("""UPDATE public.ref_store_commission_rule_versions
            SET price_min_amount=12,price_max_amount=NULL,effective_from='2026-10-02'""")
        )
        old_band, new_band = session.execute(
            text("""SELECT old_scope,new_scope
            FROM public.gov_base_data_change_intents WHERE source_kind='commission'
              AND old_scope IS NOT NULL""")
        ).one()
        assert old_band["price_min_amount"] == "9" and old_band["price_max_amount"] == "10"
        assert new_band["price_min_amount"] == "12" and new_band["price_max_amount"] is None
        assert old_band["date_from"] == "2026-10-01" and new_band["date_from"] == "2026-10-02"
        migration["downgrade"]()
        with pytest.raises(RuntimeError, match="BASE_LINKAGE_DOWNGRADE_NONEMPTY"):
            foundation["downgrade"]()


def test_two_workers_and_new_generation(isolated_session, monkeypatch):
    """Use two real connections to the disposable fixture, never an app URL."""
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.modules.base_data_linkage import queue as q

    root = Path.cwd() / "alembic/versions"
    if not root.exists():
        root = Path(__file__).resolve().parents[3] / "alembic/versions"
    from app.modules.base_data_linkage import release_policy

    monkeypatch.setattr(release_policy, "WFS_PERIOD_RELEASED", True)
    schema = "lease_" + uuid4().hex
    engine = isolated_session.get_bind()
    with Session(engine) as a, Session(engine) as b:
        a.execute(text(f"CREATE SCHEMA {schema}"))
        for db in (a, b):
            db.execute(text(f"SET search_path TO {schema}"))
            db.execute(text("SET lock_timeout='2s'"))
        with Operations.context(MigrationContext.configure(a.connection())):
            run_path(str(next(root.glob("20261226_0152_base_data_linkage.py"))))["upgrade"]()
        a.commit()
        try:

            def add(db, event):
                q.record_intent(
                    db,
                    source_account_ref="a",
                    source_kind="wfs_rate",
                    source_event_key=event,
                    old_scope=None,
                    new_scope=q.ImpactScope(date_from=date(2026, 12, 5)),
                )
                db.commit()

            def claim(db, kind):
                return q.claim_next(db, queue=kind, source_account_ref="a")

            def plan(db, token):
                q.enqueue_work(
                    db, claim=token, target_kind="operating_day", business_date=date(2026, 12, 6)
                )
                q.finish(db, token)
                db.commit()

            add(a, "first")
            intent = claim(a, "intent")
            assert intent is not None and claim(b, "intent") is None
            plan(a, intent)
            work = claim(a, "work")
            a.commit()
            add(b, "late")
            plan(b, claim(b, "intent"))
            assert q.finish(a, work) == "queued"
            a.commit()
            newer = claim(b, "work")
            assert newer.generation > work.generation
            assert q.finish(b, newer) == "done"
            b.commit()
        finally:
            b.rollback()
            a.rollback()
            a.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            a.commit()


def test_commission_capture_and_scoped_replay(isolated_session, monkeypatch):
    from decimal import Decimal
    from runpy import run_path

    from app.modules.base_data_linkage import scoped
    from app.modules.integration_sync.data_pages_mart_invariants import DAILY_TABLE, ORDER_TABLE

    db = isolated_session

    def sql(statement, **params):
        return db.execute(text(statement), params)

    root = Path.cwd() / "alembic/versions"
    if not root.exists():
        root = Path(__file__).resolve().parents[3] / "alembic/versions"
    migration = run_path(str(root / "20261226_0155_base_data_capture.py"))
    for name in ("SCOPE_SQL", "ROW_SCOPE_SQL"):
        db.connection().exec_driver_sql(migration[name])
    sql("DROP TABLE pg_temp.mart_daily_sales_item_day")
    for table in (DAILY_TABLE, ORDER_TABLE):
        columns = ", ".join(
            f"{c.name} {c.type.compile(dialect=db.get_bind().dialect)}" for c in table.columns
        )
        sql(f"CREATE TEMP TABLE {table.name} ({columns}, PRIMARY KEY(id))")
    sql("""CREATE TEMP TABLE ref_store_commission_rule_versions(
        id uuid, platform_code text, source_account_ref text, store_id text, item_id text,
        rule_scope text, commission_rate numeric, rule_version int, price_min_amount numeric,
        price_max_amount numeric, priority int, effective_from date, effective_to date,
        created_at timestamp, is_active bool)""")
    sql("""INSERT INTO ref_store_commission_rule_versions VALUES
        (gen_random_uuid(),'walmart','a','s',NULL,'price_range',.20,1,9,10,1,
         '2026-10-02','2026-10-03',now(),true)""")
    day = date(2026, 10, 2)
    ids = []
    for account, shop, sku, price, platform in (
        ("a", "s", "hit", 9, "10008"),
        ("a", "s", "upper", 10, "walmart"),
        ("a", "s", "low", 8, "walmart"),
        ("a", "shop2", "other", 9, "walmart"),
        ("b", "s", "hit", 9, "walmart"),
        ("a", "s", "foreign", 9, "other"),
    ):
        ids.append(uuid4())
        db.execute(
            DAILY_TABLE.insert().values(
                id=ids[-1],
                source_account_ref=account,
                business_date_la=day,
                platform_code=platform,
                store_id=shop,
                item_id=sku,
                msku=sku,
                local_sku=sku,
                gross_sales_qty=2,
                gross_sales_amount=price * 2,
                sales_qty=2,
                sales_amount=price * 2,
                order_count=2,
                sample_qty=0,
                sample_amount=0,
                refund_amount=2,
                commission_rate=Decimal(".10"),
                commission_fee_amount=Decimal("1.6"),
                purchase_cost_total_usd=1,
                first_leg_cost_total_usd=1,
                storage_fee_total_amount=0,
                cost_quantity=2,
                wfs_fee_source="wfs_anomaly_period",
                wfs_fee_total_amount=12,
                wfs_fee_unit_amount=6,
                wfs_fee_expected_unit_amount=3,
                wfs_low_price_surcharge_amount=2,
                calculation_warnings_json=[],
                source_lineage_json={"wfs_protected_base_usd": "5"},
                cost_status="complete",
                gross_profit_amount=Decimal(".4"),
            )
        )
    sql(
        scoped.ROLL,
        account="a",
        day=day,
        keys=["hit", "upper", "low", "other", "foreign"],
        now=scoped.v._now(),
        runner="test",
    )

    def read(table):
        return dict(sql(f"SELECT id,to_jsonb(t) FROM {table} t").all())

    daily, profit = DAILY_TABLE.name, ORDER_TABLE.name
    before, totals = read(daily), read(profit)

    def band(lower, upper, start, end):
        return sql(
            """SELECT public.base_linkage_row_scope('ref_store_commission_rule_versions',
            jsonb_build_object('store_id','s','platform_code','walmart','rule_scope','price_range',
            'price_min_amount',CAST(:lo AS numeric),'price_max_amount',CAST(:hi AS numeric),
            'effective_from',CAST(:start AS date),'effective_to',CAST(:end AS date)))""",
            lo=lower,
            hi=upper,
            start=start,
            end=end,
        ).scalar_one()

    def forbidden(*args, **kwargs):
        pytest.fail("commission replay must preserve booked costs")

    monkeypatch.setattr(scoped, "period_rates", forbidden)
    monkeypatch.setattr(scoped.v, "load_daily_sales_costs", forbidden)
    intent = dict(
        source_account_ref="a",
        source_kind="commission",
        old_scope=band(10, 12, "2026-10-01", "2026-10-02"),
        new_scope=band(9, 10, "2026-10-02", "2026-10-03"),
    )
    scoped.replay(db, intent, day)
    after, updated = read(daily), read(profit)
    assert {i for i in ids if before[i] != after[i]} == {ids[0]}
    hit = after[ids[0]]
    assert hit["commission_fee_amount"] == 3.2 and hit["gross_profit_amount"] == -1.2
    assert hit["wfs_fee_total_amount"] == 12 and hit["wfs_fee_source"] == "wfs_anomaly_period"
    assert hit["source_lineage_json"]["wfs_protected_base_usd"] == "5"
    assert updated.keys() == totals.keys()
    for key, row in updated.items():
        if row["local_sku"] == "hit":
            assert row["gross_profit_amount"] == -1.2 and row["wfs_fee_total_amount"] == 12
        else:
            assert row == totals[key]
    scoped.replay(db, intent, day)
    assert after == read(daily) and updated == read(profit)


def test_cost_scope_keeps_ambiguous_aliases(isolated_session, monkeypatch):
    from decimal import Decimal

    from app.modules.product_management import daily_sales_costs as costs

    db = isolated_session
    monkeypatch.setattr(costs.ProductManagementRepository, "get_effective_rule", lambda *_: None)
    monkeypatch.setattr(costs, "load_usd_cny_rates", lambda _: {"2026-10": Decimal(7)})
    for ddl in (
        "CREATE TEMP TABLE products(id uuid, sku text, deleted_at timestamp)",
        "CREATE TEMP TABLE dwd_lingxing_sku_product_images(source_snapshot_id uuid)",
        """CREATE TEMP TABLE dwd_lingxing_sku_identity_index(
            id uuid, product_id uuid, source_account_ref text, lingxing_sku_code text,
            mapping_status text, updated_at timestamp, is_active bool)""",
        """CREATE TEMP TABLE dwd_lingxing_sku_product_info_current(
            identity_id uuid, source_account_ref text, lingxing_sku_code text, owner_name text,
            owner_uid text, purchase_cost_currency_code text, purchase_cost_cny numeric,
            us_first_leg_cost numeric, us_first_leg_currency text, product_gross_weight_g numeric,
            package_length_cm numeric, package_width_cm numeric, package_height_cm numeric,
            source_observed_at timestamp, source_snapshot_id uuid)""",
    ):
        db.execute(text(ddl))
    for account, alias, product, current in (
        ("a", " W1 ", "P1", "C1"),
        ("a", "X", "SHARED", "C2"),
        ("a", "Shared", "P3", "C3"),
        ("a", "Straße", "P4", "C4"),
        ("a", "NOT_REQUESTED", "P5", "C5"),
        ("b", "W1", "P1", "C1"),
    ):
        params = dict(
            i=uuid4(), p=uuid4(), a=account, alias=alias, product=product, current=current
        )
        db.execute(text("INSERT INTO products VALUES(:p,:product,NULL)"), params)
        db.execute(
            text("""INSERT INTO dwd_lingxing_sku_identity_index VALUES
            (:i,:p,:a,:alias,'confirmed',now(),true)"""),
            params,
        )
        db.execute(
            text("""INSERT INTO dwd_lingxing_sku_product_info_current VALUES
            (:i,:a,:current,'owner',NULL,'CNY',20,5,'CNY',800,16,13,13,now(),NULL)"""),
            params,
        )

    def load(keys):
        return costs.load_daily_sales_costs(
            db, source_account_ref="a", business_date=date(2026, 10, 1), sku_keys=keys
        )

    assert not load({None, ""})
    keys = {"w1", "p1", "c1", "shared", "strasse"}
    selected = load(keys)
    assert set(selected) == keys - {"shared"}
    assert selected == {k: v for k, v in load(None).items() if k in keys}


def test_wfs_statement_membership_and_overlap(isolated_session):
    from app.modules.warehouse_wfs.billing_mode import BILLS, PEERS

    s = isolated_session
    s.execute(
        text("""CREATE TEMP TABLE ops_wfs_operating_rates(
        source_account_ref text, store_id text, item_id text, msku text,
        sale_day date, charged_base numeric) ON COMMIT DROP""")
    )
    s.execute(
        text(
            "ALTER TABLE pg_temp.fact_walmart_order_items ADD COLUMN IF NOT EXISTS "
            "reference_no text"
        )
    )
    s.execute(
        text(
            "CREATE TEMP TABLE fact_settlement_order_lines(\n"
            "       source_account_ref text, store_id text, item_id text, msku text,\n"
            "       purchase_order_no text, period_key text, quantity numeric, is_current "
            "boolean,\n"
            "       line_kind text, fulfillment_type text,\n"
            "        platform_order_no text GENERATED ALWAYS AS ('buyer-' || "
            "purchase_order_no) STORED) ON COMMIT DROP"
        )
    )
    _wfs_refund_tables(s)
    s.execute(
        text("""INSERT INTO fact_settlement_order_lines VALUES
       ('a','shop','i','m','n','p1',2,true,'sale','wfs'),
       ('a','shop','i','m','n','p1',1,true,'sale','wfs'),
       ('a','shop','i','m','n','p3',1,false,'sale','wfs'),
       ('a','shop','i','m','n','p4',1,true,'refund','wfs'),
       ('a','shop','i','m','n','p5',1,true,'sale','seller'),
       ('b','shop','i','m','n','p2',1,true,'sale','wfs'),
       ('a','shop','i','m','x','p1',1,true,'sale','wfs'),
       ('a','shop','i','m','x','p2',1,true,'sale','wfs')""")
    )
    s.execute(
        text("""INSERT INTO pg_temp.fact_walmart_order_items
        (source_account_ref,store_id,item_id,msku,platform_order_no,source_order_id,
         quantity,business_date_la,is_identity_current,reference_no)
        SELECT 'a','shop','i','m',po,po,CASE WHEN po='n' THEN 3 WHEN po='x' THEN 2 ELSE 1 END,
               DATE '2026-11-24',true,'buyer-' || po
        FROM unnest(ARRAY['n','x','n1','n2','n3']) AS src(po)""")
    )
    params = dict(a="a", s="shop", items=["i"], periods=["p1"], origin=uuid4())
    assert [tuple(r) for r in s.execute(text(BILLS), params)] == [("i", "m", "n", "p1", 3)]
    assert not s.execute(text(PEERS), params).all()
    # An order may occur in two collections, and the current window can
    # contain just the minority price. Exercise merging and the real SQL.
    from decimal import Decimal as D

    from app.modules.warehouse_wfs import billing_mode as b

    s.execute(
        text("""INSERT INTO fact_settlement_order_lines
       SELECT 'a','shop','i','m','n'||g,'p2',1,true,'sale','wfs'
       FROM generate_series(1,3) g""")
    )

    def row(n, fee):
        return dict(
            item="i",
            sku="m",
            sale_date="2026-11-24",
            standard="4.95",
            value=fee,
            low_price_applicable=True,
            evidence=str(uuid4()),
            _order="n" + str(n),
            _account="a",
            _store="shop",
            _qty="1",
            _settled="2026-11-27",
            _amount=fee,
            _extra="0",
        )

    s.execute(
        text("""UPDATE pg_temp.fact_settlement_order_lines
        SET wfs_fulfillment_fee_usd=CASE WHEN purchase_order_no='n1' THEN -6.61 ELSE -5.88 END
        WHERE period_key='p2' AND source_account_ref='a'""")
    )
    a, c, d = row(1, "6.61"), row(2, "5.88"), row(3, "5.88")
    assert not b.for_write(s, "a", "shop", [a, c])
    final = b.for_write(s, "a", "shop", [a] * 12 + [c, d])
    assert len(final) == 1 and D(final[0]["value"]) == D("5.88")
    assert not b.for_write(s, "a", "shop", [row(9, "9.99")])

    s.execute(
        text("INSERT INTO ops_wfs_operating_rates VALUES ('a','shop','i','m','2026-11-24',6.61)")
    )
    assert not b.for_write(s, "a", "shop", [a, c, d])


def test_wfs_po_crosscheck_and_peer_lookup(isolated_session):
    from datetime import date
    from decimal import Decimal as D
    from types import SimpleNamespace as N

    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    s.execute(
        text(
            "ALTER TABLE pg_temp.fact_walmart_order_items ADD COLUMN IF NOT EXISTS "
            "reference_no text"
        )
    )
    s.execute(
        text("""CREATE TEMP TABLE fact_settlement_order_lines(
        source_account_ref text, store_id text, item_id text, msku text,
        purchase_order_no text, platform_order_no text, period_key text, quantity numeric,
        is_current boolean DEFAULT true, line_kind text DEFAULT 'sale',
        fulfillment_type text DEFAULT 'wfs') ON COMMIT DROP""")
    )
    _wfs_refund_tables(s)
    s.execute(
        text("""INSERT INTO pg_temp.fact_settlement_order_lines
        (source_account_ref,store_id,item_id,msku,purchase_order_no,platform_order_no,period_key,quantity)
        SELECT 'a','shop','i','m',po,customer,period,qty FROM (VALUES
            (' 001 ','C01','p',1),('001','C01','p',2),
            ('002','C01','p',1),('003','C03','p',1),
            ('004','wrong','p',1),('005','C05','p',0),('006','C06','p',2),
            ('007','C07','p',NULL),('008','C08','p',0.5),('008','C08','p',0.5),
            ('009','C09','p',1),('009','C09','q',1),('010','C10','p',1),
            (NULL,'C10','p',1),('011',NULL,'p',1),('012','C12','p',1),
            ('013','C13','p',1),('013','other','p',1),
            ('014','C14','p',2),('015','C15',' ',1),('016','C16','q',1),
            ('017','C17','p',1),('018','C18','p',1),('019','C19','p',1),
            ('020','C20','p',1),('021','C21','p',1),('022','C22','p',1),
            ('different','C23','p',1),('024','C24','p',1)
        ) AS v(po,customer,period,qty)""")
    )
    s.execute(
        text("""INSERT INTO pg_temp.fact_walmart_order_items
        (source_account_ref,store_id,item_id,msku,platform_order_no,source_order_id,
         quantity,business_date_la,is_identity_current,reference_no)
        SELECT CASE WHEN po='017' THEN 'other' ELSE 'a' END,
               CASE WHEN po='018' THEN 'other' ELSE 'shop' END,
               CASE WHEN po='019' THEN 'other' ELSE 'i' END,
               CASE WHEN po='020' THEN 'other' ELSE ' m ' END,
               po,po,qty,DATE '2026-11-24',po<>'021',customer FROM (VALUES
            ('001',' C01 ',1),('001','C01',2),('002','C01',1),('003','C03',1),
            ('004','C04',1),('005','C05',1),('006','C06',1),('007','C07',1),
            ('008','C08',1),('009','C09',2),('010','C10',1),('011','C11',1),
            ('012',NULL,1),('013','C13',2),('014','C14',1),('014','other',1),
            ('015','C15',1),('016','C16',1),('017','C17',1),('018','C18',1),
            ('019','C19',1),('020','C20',1),('021','C21',1),('022',' ',1),
            ('023','C23',1),('C24','C24',1),('1','C01',3)
        ) AS v(po,customer,qty)""")
    )
    params = dict(a="a", s="shop", items=["i"], periods=["p"], origin=uuid4())
    assert sorted(tuple(x) for x in s.execute(text(b.BILLS), params)) == [
        ("i", "m", "001", "p", 3),
        ("i", "m", "002", "p", 1),
        ("i", "m", "003", "p", 1),
        ("i", "m", "016", "q", 1),
    ]
    peer = uuid4()
    for po, qty, cid in [
        ("001", 3, peer),
        ("002", 1, peer),
        ("003", 1, params["origin"]),
        ("C01", 3, uuid4()),
        ("004", 1, uuid4()),
        ("001", 2, uuid4()),
        ("016", 1, uuid4()),
        ("1", 3, uuid4()),
    ]:
        s.execute(
            text("""INSERT INTO pg_temp.fact_walmart_wfs_fee_actual
            (source_account_ref,store_id,item_id,msku,platform_order_no,sales_num,
             source_type,currency_code,collection_id)
            VALUES ('a','shop','i','m',:po,:qty,'lingxing_profit_order_v2','USD',:cid)"""),
            dict(po=po, qty=qty, cid=cid),
        )
    assert s.execute(text(b.PEERS), params).scalars().all() == [peer]
    s.execute(
        text(
            "UPDATE pg_temp.fact_settlement_order_lines SET\n"
            "        order_line_no=quantity::text,\n"
            "        wfs_fulfillment_fee_usd=-quantity*CASE WHEN "
            "trim(purchase_order_no)='001' THEN 9.82 ELSE 4.91 END\n"
            "        WHERE trim(purchase_order_no) IN ('001','002','003')"
        )
    )
    # A larger order, a repeated snapshot and a mismatched customer get no extra votes.
    day = date(2026, 11, 24)
    orders, samples = {}, []
    for po, qty, fee in [
        ("001", 3, "9.82"),
        ("001", 3, "9.82"),
        ("002", 1, "4.91"),
        ("003", 1, "4.91"),
        ("004", 1, "9.82"),
        ("023", 1, "9.82"),
    ]:
        orders["i", "m", po] = N(
            day=day, qty=D(qty), actual_fee_amount=D(fee) * qty, settlement_date=day
        )
        samples.append(
            N(
                platform_order_no=po,
                sales_units=D(qty),
                unit_fee=D(fee),
                retail_unit_price_usd=D("10.00"),
                settlement_date=day,
            )
        )
    actual = N(
        source_account_ref="a",
        store_id="shop",
        msku="m",
        unit_fee=D("4.91"),
        order_samples=samples,
        fee_scope_status="verified_wfs",
    )
    std = N(calculation_status="ok", unit_fee=D("3.45"), low_price_surcharge_applicable=True)
    decisions = b.prepare_live(
        s,
        N(id=None),
        "a",
        "shop",
        [actual],
        {"m": ["i"]},
        {("a", "shop", "i", "m"): std},
        orders,
        day,
    )
    assert set(decisions) == {("i", "m", "p")}
    winner, count, votes = decisions["i", "m", "p"]
    assert (winner, count, len(votes)) == (D("4.91"), 2, 3)
    seeds = b.ballots(actual, "i", std.unit_fee, True, "e", orders, day)
    history = b.prepare_days(s, "a", "shop", seeds)
    assert len(history) == 1 and D(history[0]["value"]) == winner


def _wfs_refund_tables(s):
    s.execute(
        text("""ALTER TABLE pg_temp.fact_settlement_order_lines
        ADD COLUMN order_line_no text DEFAULT '1', ADD COLUMN gtin text DEFAULT 'g',
        ADD COLUMN wfs_fulfillment_fee_usd numeric DEFAULT 0""")
    )
    s.execute(
        text(
            "CREATE TEMP TABLE ods_lingxing_walmart_bill_lines(\n"
            "        source_account_ref text DEFAULT 'a', store_id text DEFAULT 'shop',\n"
            "        report_key text DEFAULT 'p', customer_order_no text, purchase_order_no "
            "text,\n"
            "        customer_order_line_no text DEFAULT '1', purchase_order_line_no text,\n"
            "        partner_gtin text DEFAULT 'g', partner_item_id text DEFAULT 'm',\n"
            "        transaction_type text, transaction_description text,\n"
            "        amount_type text DEFAULT 'Product Price', ship_qty int, amount numeric,\n"
            "        fulfillment_type text DEFAULT 'WFS', currency_code text DEFAULT 'USD',\n"
            "        lx_line_id text, raw_request_ref_id text DEFAULT 'r', delete_flag int "
            "DEFAULT 0, missing_since date\n"
            "    ) ON COMMIT DROP"
        )
    )


def _wfs_refund_orders(s):
    s.execute(
        text("""ALTER TABLE pg_temp.fact_walmart_order_items
                       ADD COLUMN IF NOT EXISTS reference_no text""")
    )
    s.execute(
        text(
            "CREATE TEMP TABLE fact_settlement_order_lines(\n"
            "        source_account_ref text DEFAULT 'a', store_id text DEFAULT 'shop', "
            "item_id text DEFAULT 'i',\n"
            "        msku text DEFAULT 'm', purchase_order_no text, platform_order_no text, "
            "period_key text DEFAULT 'p',\n"
            "        quantity numeric, is_current boolean DEFAULT true, line_kind text "
            "DEFAULT 'sale',\n"
            "        fulfillment_type text DEFAULT 'wfs') ON COMMIT DROP"
        )
    )
    _wfs_refund_tables(s)
    s.execute(
        text("""CREATE TEMP TABLE ops_wfs_operating_rates(
        source_account_ref text, store_id text, item_id text, msku text,
        sale_day date, charged_base numeric) ON COMMIT DROP""")
    )
    for po, sold, ret, unit in [("full", 1, 1, 6), ("part", 3, 1, 6), ("plain", 1, 0, 7)]:
        args = dict(
            po=po,
            cu="buyer-" + po,
            sold=sold,
            ret=ret,
            net=sold - ret,
            fee=unit * sold,
            cid=uuid4(),
        )
        s.execute(
            text("""INSERT INTO pg_temp.fact_walmart_order_items
            (source_account_ref,store_id,item_id,msku,platform_order_no,source_order_id,
             quantity,business_date_la,is_identity_current,reference_no)
            VALUES ('a','shop','i','m',:po,:po,:sold,'2026-12-01',true,:cu)"""),
            args,
        )
        s.execute(
            text(
                "INSERT INTO pg_temp.fact_walmart_wfs_fee_actual\n"
                "            (source_account_ref,store_id,item_id,msku,platform_order_no,"
                "sales_num,\n"
                "             actual_fee_amount,settlement_date,source_type,currency_code,"
                "collection_id)\n"
                "            VALUES ('a','shop','i','m',:po,:sold,:fee,'2026-12-09',"
                "'lingxing_profit_order_v2','USD',:cid)"
            ),
            args,
        )
        s.execute(
            text("""INSERT INTO pg_temp.fact_settlement_order_lines
            (purchase_order_no,platform_order_no,quantity,wfs_fulfillment_fee_usd)
            VALUES (:po,:cu,:net,0-:fee)"""),
            args,
        )
        if ret:
            s.execute(
                text("""INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines
                (customer_order_no,purchase_order_no,transaction_type,transaction_description,
                 ship_qty,amount,amount_type) VALUES
                (:cu,:po,'Sale','Purchase',:sold,:sold*10,'Product Price'),
                (:cu,:po,'Refund','Return Refund',:ret,0-:ret*10,'Product Price'),
                (:cu,:po,'Service Fee','WFS Fulfillment fee',NULL,0-:fee,'Fee/Reimbursement'),
                (:cu,:po,'Sale','Purchase',:sold,1,'Product tax')"""),
                args,
            )
    return dict(a="a", s="shop", items=["i"], periods=["p"], origin=uuid4())


def test_wfs_refund_gross_and_vote(isolated_session):
    from datetime import date
    from decimal import Decimal as D
    from types import SimpleNamespace as N

    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    args = _wfs_refund_orders(s)
    # A second collection is not a second sale. An inactive sale cannot add quantity.
    s.execute(
        text(
            "INSERT INTO pg_temp.fact_walmart_wfs_fee_actual\n"
            "        (source_account_ref,store_id,item_id,msku,platform_order_no,sales_num,\n"
            "         actual_fee_amount,settlement_date,source_type,currency_code,"
            "collection_id)\n"
            "        VALUES ('a','shop','i','m','full',1,6,'2026-12-09',"
            "'lingxing_profit_order_v2','USD',:origin)"
        ),
        args,
    )
    s.execute(
        text(
            "INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines\n"
            "        (customer_order_no,purchase_order_no,transaction_type,ship_qty,amount,"
            "delete_flag,missing_since)\n"
            "        VALUES ('buyer-full','full','Sale',5,50,1,NULL),('buyer-full','full',"
            "'Sale',5,50,0,current_date)"
        )
    )
    assert sorted(tuple(x) for x in s.execute(text(b.BILLS), args)) == [
        ("i", "m", "full", "p", 1),
        ("i", "m", "part", "p", 3),
        ("i", "m", "plain", "p", 1),
    ]
    assert len(s.execute(text(b.PEERS), args).all()) == 3
    day, settled = date(2026, 12, 1), date(2026, 12, 9)
    orders, samples = {}, []
    for po, h, u in [("full", 1, 6), ("full", 1, 6), ("part", 3, 6), ("plain", 1, 7)]:
        orders["i", "m", po] = N(
            day=day, settlement_date=settled, qty=D(h), actual_fee_amount=D(h * u)
        )
        samples.append(
            N(
                platform_order_no=po,
                sales_units=D(h),
                unit_fee=D(u),
                settlement_date=settled,
                retail_unit_price_usd=D("9.99"),
            )
        )
    actual = N(
        source_account_ref="a",
        store_id="shop",
        msku="m",
        fee_scope_status="verified_wfs",
        unit_fee=D(6),
        order_samples=samples,
    )
    std = N(unit_fee=D(4), calculation_status="ok", low_price_surcharge_applicable=True)
    decisions = b.prepare_live(
        s,
        N(id=None),
        "a",
        "shop",
        [actual],
        {"m": ["i"]},
        {("a", "shop", "i", "m"): std},
        orders,
        settled,
    )
    winner, count, votes = decisions["i", "m", "p"]
    assert (winner, count, len(votes)) == (D(5), 2, 3)
    seeds = b.ballots(actual, "i", D(4), True, "e", orders, settled)
    days = b.for_write(s, "a", "shop", seeds)
    assert [(x["sale_date"], D(x["value"])) for x in days] == [("2026-12-01", D(5))]
    s.execute(
        text(
            "INSERT INTO pg_temp.ops_wfs_operating_rates VALUES ('a','shop','i','m','2026-12-01',9)"
        )
    )
    assert not b.for_write(s, "a", "shop", seeds)


def test_wfs_refund_quarantine(isolated_session):
    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    args = _wfs_refund_orders(s)

    def linked():
        return {r[2] for r in s.execute(text(b.BILLS), args)}

    for change in (
        "ship_qty=NULL",
        "ship_qty=0",
        "ship_qty=2",
        "amount=10",
        "transaction_description='Customer Return Reversal'",
        "purchase_order_no='other'",
        "customer_order_no='other'",
        "partner_gtin='other'",
        "partner_item_id='other'",
        "customer_order_line_no='other'",
        "report_key='other'",
        "currency_code='CAD'",
        "delete_flag=1",
        "missing_since=current_date",
        "store_id='other'",
        "source_account_ref='other'",
        "raw_request_ref_id=NULL",
    ):
        with s.begin_nested() as scope:
            s.execute(
                text(
                    "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET "
                    + change
                    + " WHERE purchase_order_no='full' AND transaction_type='Refund'"
                )
            )
            assert linked() == {"plain", "part"}, change
            scope.rollback()
    with s.begin_nested() as scope:
        # Another PO for the same customer, line and GTIN is ambiguous.
        s.execute(
            text("""INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines
            (customer_order_no,purchase_order_no,transaction_type,transaction_description,ship_qty,amount)
            VALUES ('buyer-full','another','Sale','Purchase',1,15)""")
        )
        assert linked() == {"plain", "part"}
        s.execute(
            text("""UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET customer_order_line_no='2'
                          WHERE purchase_order_no='another'""")
        )
        assert linked() == {"plain", "part", "full"}
        scope.rollback()
    for sql in (
        (
            "DELETE FROM pg_temp.ods_lingxing_walmart_bill_lines WHERE "
            "transaction_type='Sale' OR transaction_type='Service Fee'"
        ),
        "DELETE FROM pg_temp.ods_lingxing_walmart_bill_lines WHERE transaction_type='Service Fee'",
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET amount=1 WHERE "
            "transaction_type='Service Fee'"
        ),
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET fulfillment_type='seller' "
            "WHERE transaction_type='Sale'"
        ),
        (
            "INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines SELECT * FROM "
            "pg_temp.ods_lingxing_walmart_bill_lines WHERE transaction_type='Sale'"
        ),
        "UPDATE pg_temp.fact_walmart_wfs_fee_actual SET actual_fee_amount=12",
        "UPDATE pg_temp.fact_settlement_order_lines SET wfs_fulfillment_fee_usd=0",
        (
            "UPDATE pg_temp.fact_settlement_order_lines SET quantity=-1 WHERE "
            "purchase_order_no<>'plain'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_order_items SET reference_no='other' WHERE "
            "platform_order_no<>'plain'"
        ),
    ):
        with s.begin_nested() as scope:
            s.execute(text(sql))
            assert linked() == {"plain"}, sql
            scope.rollback()
    assert linked() == {"plain", "full", "part"}


def test_wfs_refund_split_lines(isolated_session):
    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    args = _wfs_refund_orders(s)
    s.execute(
        text(
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET ship_qty=1,amount=10\n"
            "        WHERE purchase_order_no='part' AND transaction_type='Sale' AND "
            "amount_type='Product Price'"
        )
    )
    s.execute(
        text("""UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET amount=-6
        WHERE purchase_order_no='part' AND transaction_type='Service Fee'""")
    )
    s.execute(
        text("""UPDATE pg_temp.fact_settlement_order_lines SET quantity=0,wfs_fulfillment_fee_usd=-6
        WHERE purchase_order_no='part'""")
    )
    s.execute(
        text("""INSERT INTO pg_temp.fact_settlement_order_lines
        (purchase_order_no,platform_order_no,order_line_no,quantity,wfs_fulfillment_fee_usd)
        VALUES ('part','buyer-part','2',2,-12)""")
    )
    s.execute(
        text(
            "INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines\n"
            "        (customer_order_no,purchase_order_no,customer_order_line_no,"
            "transaction_type,\n"
            "         transaction_description,ship_qty,amount,amount_type) VALUES\n"
            "        ('buyer-part','part','2','Sale','Purchase',2,20,'Product Price'),\n"
            "        ('buyer-part','part','2','Service Fee','WFS Fulfillment fee',NULL,-12,"
            "'Fee/Reimbursement')"
        )
    )
    assert [r[4] for r in s.execute(text(b.BILLS), args) if r[2] == "part"] == [3]
    s.execute(
        text("""UPDATE pg_temp.fact_settlement_order_lines SET quantity=1
                      WHERE purchase_order_no='part'""")
    )
    assert not [r for r in s.execute(text(b.BILLS), args) if r[2] == "part"]


def _wfs_split_scenario(s, large=False, price=None):
    from datetime import date
    from decimal import Decimal as D

    _wfs_refund_orders(s)
    s.execute(
        text("""ALTER TABLE pg_temp.fact_walmart_order_items
       ADD COLUMN source_order_line_id text DEFAULT '1',
       ADD COLUMN is_sample_order boolean DEFAULT false,
       ADD COLUMN order_status_raw text DEFAULT '9',
       ADD COLUMN lingxing_unit_price_usd numeric, ADD COLUMN source_raw_request_ref_id uuid""")
    )
    s.execute(
        text("""CREATE TEMP TABLE fact_walmart_sample_order_items(
        source_account_ref text,store_id text,source_order_id text,platform_order_no text,
        source_order_line_id text,is_valid_sample boolean,is_cancelled boolean) ON COMMIT DROP""")
    )
    day = date(2026, 12, 9 if large else 5)
    rate = D(price or ("15.99" if large else "12.99"))
    n = 30 if large else 2
    amt = D("93.16" if large else "9.82")
    # PO, current inventory-side order quantity, original billed quantity, debits.
    parts = (
        [("one", 9, 9, ["9.32", "27.95"]), ("two", 21, 18, ["55.89"]), ("three", 3, 3, [])]
        if large
        else [("one", 1, 1, ["4.91", "4.91"]), ("two", 1, 1, []), ("three", 1, 0, [])]
    )
    s.execute(
        text("""INSERT INTO pg_temp.fact_settlement_order_lines
         (purchase_order_no,platform_order_no,period_key,quantity,wfs_fulfillment_fee_usd,gtin)
         VALUES (:po,'C','bill',:n,0-:amt,:gt)"""),
        dict(po="two" if large else "one", n=n, amt=amt, gt="" if large else "gt"),
    )
    seeds = []
    batches = [uuid4() for _ in range(5)]
    for po, qty, sold, fees in parts:
        args = dict(po=po, qty=qty, sold=sold, price=rate, gt="" if large else "gt", day=day)
        s.execute(
            text("""INSERT INTO pg_temp.fact_walmart_order_items
            (source_account_ref,store_id,item_id,msku,platform_order_no,source_order_id,
             quantity,business_date_la,is_identity_current,reference_no,lingxing_unit_price_usd)
            VALUES ('a','shop','i','m',:po,:po,:qty,:day,true,'C',:price)"""),
            args,
        )
        if not sold:
            continue
        s.execute(
            text("""INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines
            (customer_order_no,purchase_order_no,report_key,transaction_type,transaction_description,
             ship_qty,amount,partner_gtin,lx_line_id) VALUES
            ('C',:po,'bill','Sale','Purchase',:sold,:price*:sold,:gt,:id)"""),
            dict(args, id="sale-" + po),
        )
        for idx, f in enumerate(fees):
            s.execute(
                text("""INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines
                (customer_order_no,purchase_order_no,report_key,transaction_type,transaction_description,
                 ship_qty,amount,amount_type,partner_gtin,lx_line_id) VALUES
                ('C',:po,'bill','Adjustment','WFS Fulfillment fee',0,0-:fee,'Fee',:gt,:id)"""),
                dict(args, fee=D(f), id=po + str(idx)),
            )
        if not fees:
            continue
        debit = sum(map(D, fees))
        for cid in batches:
            s.execute(
                text(
                    "INSERT INTO pg_temp.fact_walmart_wfs_fee_actual\n"
                    "                (source_account_ref,store_id,item_id,msku,"
                    "platform_order_no,sales_num,\n"
                    "                 actual_fee_amount,settlement_date,source_type,"
                    "currency_code,collection_id)\n"
                    "                VALUES ('a','shop','i','m',:po,:sold,:fee,'2026-12-09',"
                    "'lingxing_profit_order_v2','USD',:cid)"
                ),
                dict(args, fee=debit, cid=cid),
            )
        if qty == sold:
            add = int(rate < 10)
            seeds.append(
                dict(
                    item="i",
                    sku="m",
                    sale_date=str(day),
                    _settled="2026-12-09",
                    _order=po,
                    _account="a",
                    _store="shop",
                    _amount=str(debit),
                    _qty=str(sold),
                    value=str((debit / sold).quantize(D("0.01")) - add),
                    standard="3.45",
                    low_price_applicable=True,
                    _extra=str(add),
                    evidence="test",
                )
            )
    return seeds


def _wfs_split_decision(s, seeds):
    from app.modules.warehouse_wfs import billing_mode as b

    return b.resolve(s, "a", "shop", seeds, None)[0]


def test_wfs_split_pair(isolated_session):
    from decimal import Decimal as D

    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    seeds = _wfs_split_scenario(s)
    winner, count, rows = _wfs_split_decision(s, seeds * 5)["i", "m", "bill"]
    assert (winner, count, len(rows)) == (D("4.91"), 1, 1)
    assert (D(rows[0]["_qty"]), D(rows[0]["_amount"])) == (2, D("9.82"))
    assert seeds[0]["_qty"] == "1" and seeds[0]["value"] == "9.82"
    assert len(b.for_write(s, "a", "shop", seeds * 5)) == 1
    s.execute(
        text(
            "INSERT INTO pg_temp.ops_wfs_operating_rates VALUES ('a','shop','i','m','2026-12-05',6)"
        )
    )
    assert not b.for_write(s, "a", "shop", seeds)


def test_wfs_split_thirty(isolated_session):
    from datetime import date
    from decimal import Decimal as D
    from types import SimpleNamespace as N

    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    seeds = _wfs_split_scenario(s, True)
    winner, count, rows = _wfs_split_decision(s, seeds * 5)["i", "m", "bill"]
    assert (winner, count, len(rows)) == (D("3.11"), 1, 1)
    assert (D(rows[0]["_qty"]), D(rows[0]["_amount"])) == (30, D("93.16"))
    day = date(2026, 12, 9)
    sample = N(
        platform_order_no="one",
        sales_units=D(9),
        unit_fee=D("4.14"),
        settlement_date=day,
        retail_unit_price_usd=D("15.99"),
    )
    actual = N(
        source_account_ref="a",
        store_id="shop",
        msku="m",
        fee_scope_status="verified_wfs",
        unit_fee=D("4.14"),
        order_samples=[sample],
    )
    order = N(day=day, qty=D(9), settlement_date=day, actual_fee_amount=D("37.27"))
    std = N(unit_fee=D("3.45"), calculation_status="ok", low_price_surcharge_applicable=True)
    live = b.prepare_live(
        s,
        N(id=None),
        "a",
        "shop",
        [actual],
        {"m": ["i"]},
        {("a", "shop", "i", "m"): std},
        {("i", "m", "one"): order},
        day,
    )
    assert live["i", "m", "bill"][0] == winner
    assert b.case_for_period(None, std, live, "i", "m") is None
    history = b.for_write(s, "a", "shop", seeds * 5)
    assert len(history) == 1 and D(history[0]["value"]) == winner
    assert not _wfs_split_decision(s, [dict(seeds[0], _order="two", _qty="21")])
    vals = s.execute(
        text(b.PEERS), dict(a="a", s="shop", items=["i"], periods=["bill"], origin=uuid4())
    ).all()
    assert len(vals) == 5


def test_wfs_split_low_once(isolated_session):
    from decimal import Decimal as D

    s = isolated_session
    seeds = _wfs_split_scenario(s, price="9.99")
    fee, count, rows = _wfs_split_decision(s, seeds)["i", "m", "bill"]
    assert fee == D("3.91") and count == 1 and D(rows[0]["_extra"]) == 1
    assert D(rows[0]["_amount"]) == D("9.82")
    s.execute(
        text(
            "UPDATE pg_temp.fact_walmart_order_items SET lingxing_unit_price_usd=10 "
            "WHERE reference_no='C'"
        )
    )
    s.execute(
        text(
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET amount=10 WHERE "
            "transaction_type='Sale' AND customer_order_no='C'"
        )
    )
    assert not _wfs_split_decision(s, seeds)
    assert _wfs_split_decision(s, [dict(seeds[0], value="9.82", _extra="0")])["i", "m", "bill"][
        0
    ] == D("4.91")


def test_wfs_split_overlap(isolated_session):
    from decimal import Decimal as D

    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    seeds = _wfs_split_scenario(s, True)
    s.execute(
        text(
            "UPDATE pg_temp.fact_walmart_order_items SET quantity=18 WHERE platform_order_no='two'"
        )
    )
    other = dict(seeds[0], _order="two", _qty="18", _amount="55.89", value="3.11")
    for ballots in (seeds + [other] * 5, [other] * 5 + seeds):
        w, n, rows = _wfs_split_decision(s, ballots)["i", "m", "bill"]
        assert (w, n, len(rows), D(rows[0]["_amount"])) == (D("3.11"), 1, 1, D("93.16"))
    links, _ = b.load_bill_inputs(s, "a", "shop", seeds, None)
    d = b.decide(seeds + [other], links, "a", "shop")
    assert len(b.observations(d, links, [other])) == 1
    assert not _wfs_split_decision(s, seeds + [dict(other, _amount="999")])
    assert not _wfs_split_decision(s, seeds + [other, dict(other, _amount="999")])
    s.execute(
        text(
            "UPDATE pg_temp.fact_settlement_order_lines SET period_key='bill' WHERE "
            "purchase_order_no='plain'"
        )
    )
    combined = seeds + [other] + [dict(other, _order="plain", _qty="1", _amount="7", value="7")]
    w, n, rows = _wfs_split_decision(s, combined)["i", "m", "bill"]
    assert (w, n, len(rows)) == (None, 1, 2)


def test_wfs_split_reject(isolated_session):
    s = isolated_session
    seeds = _wfs_split_scenario(s, True)
    for sql in (
        "UPDATE pg_temp.fact_settlement_order_lines SET quantity=33 WHERE platform_order_no='C'",
        (
            "UPDATE pg_temp.fact_settlement_order_lines SET wfs_fulfillment_fee_usd=-93.15 "
            "WHERE platform_order_no='C'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_order_items SET business_date_la='2026-12-08' WHERE "
            "platform_order_no='three'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_order_items SET reference_no='bad' WHERE "
            "platform_order_no='three'"
        ),
        "UPDATE pg_temp.fact_walmart_order_items SET quantity=22 WHERE platform_order_no='two'",
        (
            "UPDATE pg_temp.fact_walmart_order_items SET is_sample_order=true WHERE "
            "platform_order_no='two'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_order_items SET order_status_raw='7' WHERE "
            "platform_order_no='two'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_order_items SET lingxing_unit_price_usd=NULL WHERE "
            "platform_order_no='two'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_order_items SET lingxing_unit_price_usd=8 WHERE "
            "platform_order_no='three'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_wfs_fee_actual SET actual_fee_amount=55.88 WHERE "
            "platform_order_no='two'"
        ),
        (
            "UPDATE pg_temp.fact_walmart_wfs_fee_actual SET settlement_date='2026-12-10' "
            "WHERE platform_order_no='two'"
        ),
        "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET amount=9.32 WHERE lx_line_id='one0'",
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET partner_gtin='wrong' WHERE "
            "lx_line_id='one0'"
        ),
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET report_key='other' WHERE "
            "lx_line_id='one0'"
        ),
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET currency_code='CAD' WHERE "
            "lx_line_id='one0'"
        ),
        "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET delete_flag=1 WHERE lx_line_id='one0'",
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET missing_since=current_date "
            "WHERE lx_line_id='one0'"
        ),
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET lx_line_id='one1' WHERE "
            "lx_line_id='one0'"
        ),
        (
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET raw_request_ref_id=NULL "
            "WHERE lx_line_id='one0'"
        ),
        (
            "INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines SELECT * FROM "
            "pg_temp.ods_lingxing_walmart_bill_lines WHERE lx_line_id='one0'"
        ),
        (
            "INSERT INTO pg_temp.fact_walmart_wfs_fee_actual SELECT * FROM "
            "pg_temp.fact_walmart_wfs_fee_actual WHERE platform_order_no='two'"
        ),
    ):
        with s.begin_nested() as scope:
            s.execute(text(sql))
            assert not _wfs_split_decision(s, seeds), sql
            scope.rollback()
    assert _wfs_split_decision(s, seeds)


def test_wfs_split_refund_and_price_hold(isolated_session):
    from decimal import Decimal as D

    from app.modules.warehouse_wfs import billing_mode as b

    s = isolated_session
    seeds = _wfs_split_scenario(s)
    s.execute(
        text("""UPDATE pg_temp.fact_settlement_order_lines SET quantity=1
                        WHERE platform_order_no='C'""")
    )
    s.execute(
        text("""INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines
           (customer_order_no,purchase_order_no,report_key,transaction_type,transaction_description,
            ship_qty,amount,partner_gtin,lx_line_id) VALUES
           ('C','two','bill','Refund','Return Refund',1,-12.99,'gt','refund-two')""")
    )
    d, links = b.resolve(s, "a", "shop", seeds, None)
    assert list(links.reconciled.values()) == [(2, D("9.82"))]
    assert d["i", "m", "bill"][:2] == (D("4.91"), 1)
    s.execute(
        text("""UPDATE pg_temp.fact_walmart_order_items SET lingxing_unit_price_usd=NULL
                       WHERE platform_order_no='one'""")
    )
    d, links = b.resolve(s, "a", "shop", seeds, None)
    assert not d and ("i", "m", "one") in links.unpriced
    assert list(links.reconciled.values()) == [(2, D("9.82"))]
    s.execute(
        text("""UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET
            transaction_description='Customer Return Reversal' WHERE lx_line_id='refund-two'""")
    )
    d, links = b.resolve(s, "a", "shop", seeds, None)
    assert not d and not links.reconciled


def test_archive_exact_replay(isolated_session):
    import json
    from datetime import date
    from decimal import Decimal as D

    from sqlalchemy.orm import Session

    from app.modules.warehouse_wfs.history_archive import active, history_prices
    from app.modules.warehouse_wfs.lingxing_order_price import day_prices
    from app.modules.warehouse_wfs.operating_rates import matched_orders

    engine = isolated_session.get_bind()
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as con,
        Session(con) as s,
    ):
        for ddl in [
            (
                "CREATE TEMP TABLE fact_walmart_order_items(source_account_ref text,store_id "
                "text,item_id text,\n"
                "                msku text, platform_order_no text, source_order_id text,"
                "source_order_line_id text,\n"
                "                quantity numeric, business_date_la date, "
                "is_identity_current bool, reference_no text,\n"
                "                local_sku text, provider_item_id text, "
                "item_id_resolution_source text,\n"
                "                source_purchase_at_raw text, order_status_raw text,"
                "is_sample_order bool,\n"
                "                source_raw_request_ref_id uuid,lingxing_unit_price_usd "
                "numeric)"
            ),
            """CREATE TEMP TABLE fact_walmart_sample_order_items AS SELECT *,false is_valid_sample,
                false is_cancelled FROM fact_walmart_order_items WHERE false""",
            (
                "CREATE TEMP TABLE mart_daily_sales_item_day(source_account_ref text,"
                "store_id text,item_id text,\n"
                "                msku text,business_date_la date,sales_qty numeric,"
                "sales_amount numeric,wfs_low_price_surcharge_amount numeric,\n"
                "                platform_code text,sales_currency_code text,"
                "wfs_fee_currency_code text,cost_quantity numeric,\n"
                "                wfs_fee_source text,wfs_fee_actual_total_amount numeric,"
                "sample_qty numeric,\n"
                "                wfs_fee_expected_total_amount numeric,wfs_fee_total_amount "
                "numeric,local_sku text)"
            ),
            (
                "CREATE TEMP TABLE fact_settlement_order_lines(source_account_ref text,"
                "store_id text,item_id text,\n"
                "                msku text,purchase_order_no text,platform_order_no text,"
                "period_key text,quantity numeric,\n"
                "                wfs_fulfillment_fee_usd numeric,is_current bool,line_kind "
                "text,fulfillment_type text)"
            ),
            (
                "CREATE TEMP TABLE fact_walmart_wfs_fee_actual(source_account_ref text,"
                "store_id text,item_id text,\n"
                "                msku text,platform_order_no text,sales_num numeric,"
                "actual_fee_amount numeric,settlement_date date,\n"
                "                collection_id uuid,currency_code text,source_type text,id "
                "uuid)"
            ),
            "CREATE TEMP TABLE gov_raw_retention_policies(id int,policy_key text)",
            "CREATE TEMP TABLE gov_integration_sync_runs(id uuid,source_account_ref text)",
            (
                "CREATE TEMP TABLE ods_api_raw_request_refs(raw_blob_id uuid,run_id uuid,"
                "is_success bool)"
            ),
            (
                "CREATE TEMP TABLE ods_api_raw_blobs(id uuid,retention_policy_id int,"
                "storage_mode text,payload_json jsonb)"
            ),
            (
                "INSERT INTO gov_raw_retention_policies VALUES(1,"
                "'lingxing-data-pages-order-v2-list-v1')"
            ),
            """INSERT INTO fact_walmart_order_items VALUES
                ('a','s','i','sku','po','oid','line',1,'2026-12-03',true,'cust','local',null,
                'listing_local_sku_unique','1796328000','9',false,null,null)""",
            """INSERT INTO mart_daily_sales_item_day VALUES('a','s','i','sku','2026-12-03',
                1,9.99,1,'10008','USD','USD',1,'product_management',NULL,0,3.45,4.45,'local')""",
            (
                "INSERT INTO fact_settlement_order_lines VALUES('a','s','i','sku','po',"
                "'cust','bill',1,-4.01,true,'sale','wfs')"
            ),
        ]:
            s.execute(text(ddl))
        batch = uuid4()
        s.execute(
            text("""INSERT INTO fact_walmart_wfs_fee_actual VALUES
            ('a','s','i','sku','po',1,4.01,'2026-12-04',:b,'USD','lingxing_profit_order_v2',:f)"""),
            dict(b=batch, f=uuid4()),
        )

        def page(price):
            doc = dict(
                data=dict(
                    list=[
                        dict(
                            store_id="s",
                            global_order_no="oid",
                            amount_currency="USD",
                            global_purchase_time=1796328000,
                            item_info=[
                                dict(
                                    msku="sku",
                                    order_item_no="line",
                                    unit_price_amount=price,
                                    quantity=1,
                                    local_sku="local",
                                    platform_order_no="po",
                                )
                            ],
                        )
                    ]
                )
            )
            s.execute(
                text("INSERT INTO ods_api_raw_blobs VALUES (:id,1,'database',cast(:v AS jsonb))"),
                dict(id=uuid4(), v=json.dumps(doc)),
            )

        page("9.99")
        day = date(2026, 12, 3)
        scope = [("a", "s", "i", "sku")]

        def priced():
            return day_prices(s, "a", day, [("s", "i", "sku")])["s", "i", "sku"][0]

        assert not priced()
        with history_prices(s, scope, day) as idx:
            assert len(idx.prices) == 1 and priced() == [(1, D("9.99"))]
        assert not priced() and active(s) is None
        s.execute(text("UPDATE pg_temp.fact_walmart_order_items SET is_identity_current=false"))
        with history_prices(s, scope, day) as idx:
            assert len(idx.past) == 1 and priced() == [(1, D("9.99"))]
            assert matched_orders(s, "a", "s", batch)["i", "sku", "po"].qty == 1
        s.execute(text("UPDATE pg_temp.fact_walmart_order_items SET source_order_line_id='legacy'"))
        with history_prices(s, scope, day) as idx:
            assert idx.coverage["matched"] == 0 and len(idx.past) == 1
            assert idx.coverage["行号重联后账单通过订单组"] == 1
            assert priced() == [(1, D("9.99"))]
        s.execute(
            text(
                "INSERT INTO pg_temp.fact_walmart_sample_order_items SELECT *,true,false "
                "FROM pg_temp.fact_walmart_order_items"
            )
        )
        s.execute(
            text("UPDATE pg_temp.fact_walmart_sample_order_items SET source_order_line_id='line'")
        )
        with history_prices(s, scope, day) as idx:
            assert not idx.daily and not idx.past
        s.execute(text("DELETE FROM pg_temp.fact_walmart_sample_order_items"))
        s.execute(text("UPDATE pg_temp.fact_walmart_order_items SET source_order_line_id='line'"))
        s.execute(text("UPDATE pg_temp.fact_walmart_order_items SET item_id=NULL"))
        with history_prices(s, scope, day) as idx:
            assert len(idx.past) == 1 and priced() == [(1, D("9.99"))]
        s.execute(text("UPDATE pg_temp.mart_daily_sales_item_day SET local_sku='other'"))
        with history_prices(s, scope, day) as idx:
            assert not idx.past
        page("10.00")
        with history_prices(s, scope, day) as idx:
            assert not idx.past and not idx.prices and idx.coverage["ambiguous"] == 1
        s.rollback()


def test_wfs_split_parent_original_price(isolated_session):
    from decimal import Decimal as D

    s = isolated_session
    seeds = _wfs_split_scenario(s, True)
    stmt = text(
        "UPDATE pg_temp.fact_walmart_order_items SET lingxing_unit_price_usd=:v WHERE "
        "platform_order_no='two'"
    )
    for v in ("13.705713", "13.705715", "9.99", "13.70", "13.7057141"):
        s.execute(stmt, dict(v=D(v)))
        assert not _wfs_split_decision(s, seeds)
    s.execute(stmt, dict(v=D("13.705714")))
    w, n, rows = _wfs_split_decision(s, seeds * 5)["i", "m", "bill"]
    assert (w, n, len(rows)) == (D("3.11"), 1, 1)
    assert (D(rows[0]["_qty"]), D(rows[0]["_amount"])) == (30, D("93.16"))
    s.execute(
        text(
            "UPDATE pg_temp.ods_lingxing_walmart_bill_lines SET amount=amount+0.01 WHERE "
            "lx_line_id='sale-two'"
        )
    )
    assert not _wfs_split_decision(s, seeds)


def test_wfs_split_parent_threshold_conflict(isolated_session):

    s = isolated_session
    seeds = _wfs_split_scenario(s, True, price="10.50")
    s.execute(
        text(
            "UPDATE pg_temp.fact_walmart_order_items SET lingxing_unit_price_usd=9 WHERE "
            "platform_order_no='two'"
        )
    )
    assert not _wfs_split_decision(s, seeds)


def test_wfs_two_way_proof(isolated_session):
    from datetime import date
    from decimal import Decimal as D
    from uuid import uuid4

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from app.modules.warehouse_wfs.operating_rates import period_rates
    from app.modules.warehouse_wfs.settled_basis import audit_candidate, books, read, supplement

    with (
        isolated_session.get_bind()
        .connect()
        .execution_options(isolation_level="REPEATABLE READ") as con,
        Session(con) as s,
    ):
        day = date(2026, 12, 3)
        batch = uuid4()
        for ddl in [
            (
                "CREATE TEMP TABLE fact_walmart_order_items(source_account_ref text,store_id "
                "text,item_id text,\n"
                "                msku text,platform_order_no text,source_order_id text,"
                "quantity numeric,business_date_la date,\n"
                "                is_identity_current bool,reference_no text,order_status_raw "
                "text,is_sample_order bool)"
            ),
            """CREATE TEMP TABLE fact_walmart_sample_order_items AS SELECT *,false is_valid_sample,
                false is_cancelled FROM fact_walmart_order_items WHERE false""",
            (
                "CREATE TEMP TABLE mart_daily_sales_item_day(source_account_ref text,"
                "store_id text,item_id text,\n"
                "                msku text,business_date_la date,sales_qty numeric,"
                "sales_amount numeric,wfs_low_price_surcharge_amount numeric,\n"
                "                platform_code text,sales_currency_code text,"
                "wfs_fee_currency_code text,cost_quantity numeric,\n"
                "                wfs_fee_source text,wfs_fee_actual_total_amount numeric,"
                "sample_qty numeric,\n"
                "                wfs_fee_expected_total_amount numeric,wfs_fee_total_amount "
                "numeric,local_sku text,\n"
                "                wfs_fee_expected_unit_amount numeric,gross_sales_qty "
                "numeric,gross_sales_amount numeric,\n"
                "                sample_amount numeric,source_lineage_json jsonb)"
            ),
            (
                "CREATE TEMP TABLE fact_settlement_order_lines(source_account_ref text,"
                "store_id text,item_id text,\n"
                "                msku text,purchase_order_no text,platform_order_no text,"
                "period_key text,quantity numeric,\n"
                "                wfs_fulfillment_fee_usd numeric,is_current bool,line_kind "
                "text,fulfillment_type text)"
            ),
            (
                "CREATE TEMP TABLE fact_walmart_wfs_fee_actual(source_account_ref text,"
                "store_id text,item_id text,\n"
                "                msku text,platform_order_no text,sales_num numeric,"
                "actual_fee_amount numeric,settlement_date date,\n"
                "                collection_id uuid,currency_code text,source_type text,id "
                "uuid)"
            ),
            (
                "CREATE TEMP TABLE ops_wfs_operating_rates(source_account_ref text,store_id "
                "text,\n"
                "                item_id text,msku text,sale_day date,charged_base numeric,"
                "standard_base numeric,low_price_applicable bool)"
            ),
            (
                "CREATE TEMP TABLE gov_wfs_settlement_collections(id uuid,source_account_ref "
                "text,store_id text,\n"
                "                window_start date,window_end date,finished_at timestamptz,"
                "run_id uuid,wfs_scope_status text,\n"
                "                collection_status text,verified_count int,error_code text,"
                "invalid_count int,expected_total int,\n"
                "                captured_count int,accepted_count int,"
                "business_excluded_count int,missing_identity_count int,\n"
                "                missing_store_count int,duplicate_count int)"
            ),
            (
                "CREATE TEMP TABLE gov_integration_sync_run_events(run_id uuid,safe_details "
                "jsonb,event_type text)"
            ),
            (
                "CREATE TEMP TABLE ods_lingxing_walmart_bill_lines(source_account_ref text,"
                "store_id text,purchase_order_no text,\n"
                "                customer_order_no text,partner_item_id text,report_key text,"
                "lx_line_id text,amount numeric,\n"
                "                ship_qty numeric,transaction_description text,amount_type "
                "text,transaction_type text,\n"
                "                raw_request_ref_id text,currency_code text,delete_flag int,"
                "missing_since date,fulfillment_type text)"
            ),
            """INSERT INTO pg_temp.fact_walmart_order_items VALUES
                ('a','s','i','sku','po','o',10,'2026-12-03',true,'cust','9',false)""",
            """INSERT INTO pg_temp.mart_daily_sales_item_day VALUES('a','s','i','sku','2026-12-03',
                10,89.90,10,'10008','USD','USD',10,'product_management',NULL,0,34.50,44.50,'local',4.45,10,89.90,0,NULL)""",
            (
                "INSERT INTO pg_temp.fact_settlement_order_lines VALUES ('a','s','i','sku',"
                "'po','cust','bill',0,-40.05,true,'sale','wfs')"
            ),
            (
                "INSERT INTO pg_temp.ops_wfs_operating_rates VALUES ('a','s','i','sku',"
                "'2026-12-03',3.01,3.45,true)"
            ),
            (
                "INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines VALUES\n"
                "                ('a','s','po','cust','sku','bill','1',89.90,10,'purchase',"
                "'Product Price','Sale','ref','USD',0,NULL,'WFS'),\n"
                "                ('a','s','po','cust','sku','bill','2',-89.90,10,'return',"
                "'Product Price','Refund','ref','USD',0,NULL,'WFS'),\n"
                "                ('a','s','po','cust','sku','bill','3',-40.05,10,'WFS "
                "Fulfillment fee','Fee','Other','ref','USD',0,NULL,'WFS')"
            ),
        ]:
            s.execute(text(ddl))
        s.execute(
            text("""INSERT INTO pg_temp.gov_wfs_settlement_collections VALUES
            (:b,'a','s','2026-12-01','2026-12-11',now(),:run,'verified_wfs','verified',1,NULL,0,1,1,1,0,0,0,0)"""),
            dict(b=batch, run=uuid4()),
        )
        s.execute(
            text("""INSERT INTO pg_temp.fact_walmart_wfs_fee_actual VALUES
            ('a','s','i','sku','po',10,40.05,'2026-12-05',:b,'USD','lingxing_profit_order_v2',:f)"""),
            dict(b=batch, f=uuid4()),
        )
        scope = [("a", "s", "i", "sku")]
        k = (*scope[0], str(day))
        d = books(s, scope, day, day)[k]
        assert d["basis"] == D("3.45")
        proof = read(s, scope, day, day)[k]
        assert proof["po"]["debit"] == D("40.05") and proof["po"]["net"] == 0
        entries = list(
            supplement(
                {"po": [dict(qty=10, price=D("8.99"), day=day, customer="cust")]},
                proof,
                d,
                {("i", "sku", "po"): ("bill", 10)},
                {},
                {str(batch)},
                set(),
            )
        )
        assert len(entries) == 1 and audit_candidate(entries)[1].evidence_status == "NO_OVERCHARGE"
        key = ("s", "i", "sku")
        assert period_rates(s, "a", day)[key] == D("3.005")
        from sqlalchemy import event

        carry_queries = []

        def capture_carry(conn, cursor, statement, parameters, context, many):
            carry_queries.append(statement)

        event.listen(con, "before_cursor_execute", capture_carry)
        try:
            assert period_rates(s, "a", date(2026, 12, 4))[key] == D("3.01")
        finally:
            event.remove(con, "before_cursor_execute", capture_carry)
        assert len(carry_queries) == 1
        assert "ods_lingxing_walmart_bill_lines" not in carry_queries[0]
        s.execute(
            text(
                "INSERT INTO pg_temp.ops_wfs_operating_rates SELECT "
                "source_account_ref,store_id,item_id,msku,DATE '2026-12-04',"
                "charged_base,standard_base,low_price_applicable "
                "FROM pg_temp.ops_wfs_operating_rates WHERE sale_day=DATE '2026-12-03'"
            )
        )
        assert period_rates(s, "a", date(2026, 12, 4))[key] == D("3.01")
        s.execute(
            text(
                "UPDATE pg_temp.gov_wfs_settlement_collections SET "
                "collection_status='partial',invalid_count=1,expected_total=2,"
                "captured_count=2,error_code='SYNC_WFS_V2_ORDER_REVIEW_REQUIRED'"
            )
        )
        assert not read(s, scope, day, day)
        s.execute(
            text(
                "INSERT INTO pg_temp.gov_integration_sync_run_events\n"
                "          SELECT run_id,jsonb_build_object('collection_id',id,'store_id',"
                "'s','review_count',1,\n"
                "          'isolated_mskus',jsonb_build_array('other')),"
                "'wfs_v2_order_isolation' FROM pg_temp.gov_wfs_settlement_collections"
            )
        )
        assert read(s, scope, day, day)[k] == proof
        from types import SimpleNamespace

        index = SimpleNamespace(
            past={(*scope[0], "po"): ([dict(qty=10, day=str(day))], proof["po"])}
        )
        s.execute(text("UPDATE pg_temp.fact_walmart_order_items SET is_identity_current=false"))
        assert not read(s, scope, day, day)
        assert read(s, scope, day, day, index)[k] == proof
        s.execute(text("UPDATE pg_temp.fact_walmart_order_items SET is_identity_current=true"))
        s.execute(
            text(
                "UPDATE pg_temp.gov_integration_sync_run_events SET "
                "safe_details=jsonb_set(safe_details,'{isolated_mskus}',"
                "jsonb_build_array('sku'))"
            )
        )
        assert not read(s, scope, day, day)
        s.execute(
            text("UPDATE pg_temp.gov_wfs_settlement_collections SET collection_status='verified'")
        )
        s.execute(
            text(
                "INSERT INTO pg_temp.ods_lingxing_walmart_bill_lines SELECT * FROM "
                "pg_temp.ods_lingxing_walmart_bill_lines WHERE lx_line_id='3'"
            )
        )
        assert not read(s, scope, day, day)
        s.rollback()
