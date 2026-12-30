"""Shared release gates and real PostgreSQL replay checks."""

from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app.modules.base_data_linkage import release_policy as policy
from app.modules.integration_sync import wfs_rebuild_guard as guard
from app.modules.warehouse_wfs import order_surcharge as lp

from .test_wfs_v12 import DAY, KEY, change, observe
from .test_wfs_v12 import db as pg_db  # noqa: F401


def test_default_and_invalid_values(monkeypatch):
    from runpy import run_path

    names = [
        "SZZSBJ_" + k + "_RELEASED"
        for k in ("ACTUAL_WFS_SALES_DATE", "OPERATING_LINKAGE", "WFS_PERIOD")
    ]
    for k in names:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("SZZSBJ_LOCAL_LINKAGE", raising=False)
    env = run_path(policy.__file__)
    assert not any(env[k[7:]] for k in names)
    for k in names:
        monkeypatch.setenv(k, "1")
        env = run_path(policy.__file__)
        assert env["allow_wfs_period_write"]() == (k == names[2])
        assert env["allow_operating"]() == (k == names[1])
        assert env["use_order_prices"]() == (k != names[1])
        monkeypatch.setenv(k, "yes")
        with pytest.raises(ValueError):
            run_path(policy.__file__)
        monkeypatch.delenv(k)
    monkeypatch.setenv(names[0], "1")
    monkeypatch.setenv(names[2], "1")
    with pytest.raises(ValueError):
        run_path(policy.__file__)


@pytest.mark.parametrize("base", ["5.00", "3.45"])
def test_partial_evidence_progress_and_freeze(request, monkeypatch, base):
    db = request.getfixturevalue("pg_db")
    observe(db, DAY, base, "3.45")
    total = D(base) * 3
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        db.execute(
            text(f"""UPDATE {table} SET sales_qty=3,cost_quantity=3,sales_amount=30,
        wfs_fee_expected_unit_amount=3.45,wfs_fee_expected_total_amount=10.35,
        wfs_fee_total_amount=11.35,wfs_low_price_surcharge_amount=1,
        source_lineage_json=jsonb_build_object('wfs_order_surcharge_v1',
        jsonb_build_object('state','partial','covered','1','units','1'))""")
        )

    def daily():
        return db.execute(text("select * from mart_daily_sales_item_day")).mappings().one()

    # Mixed 8,9,13 orders average exactly $10. Neither partial nor full
    # order coverage may override the daily price.
    for prices in ([8], [8, 9], [8, 9, 13], [13, 9, 8], [10, 11, 9]):
        evidence = ([(D(1), D(p)) for p in prices], 3, D(3))
        monkeypatch.setattr(lp, "load_day", lambda *a, e=evidence: {KEY: e})
        change(db)
        after = daily()
        assert after["source_lineage_json"][lp.PROOF]["state"] == lp.DAILY
        for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
            assert db.execute(
                text(f"""select wfs_low_price_surcharge_amount,wfs_fee_total_amount,
            gross_profit_amount from {table}""")
            ).one() == (0, total, D("31.35") - total)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", False)
    monkeypatch.setattr(guard, "period_rates", lambda *a: pytest.fail("paused rates read"))
    _, rates = guard.snapshot(db, "a", DAY)
    if base == "5.00":
        assert rates[KEY] == 5
    else:
        assert not rates
    assert lp.booked_extra(daily(), daily()) == 0
    with pytest.raises(RuntimeError, match="WFS_PERIOD_PAUSED"):
        from app.modules.warehouse_wfs.rate_replay import replay_wfs

        replay_wfs(db, "a", DAY, "TRUE", {}, rates)


def test_paid_units_with_samples():
    row = dict(sales_qty=D(3), cost_quantity=D(4), sample_qty=D(1), sales_currency_code="USD")
    assert not lp.disputed_sale(row)
    assert lp.decide(row, ([(1, D(8)), (2, D(10))], 2, 3), True)[0] == 1
    assert lp.disputed_sale(dict(row, cost_quantity=2))


@pytest.mark.parametrize("other", [False, True])
def test_cost_state_at_constant_fee(request, monkeypatch, other):
    db = request.getfixturevalue("pg_db")
    observe(db, DAY, "3.45", "3.45")
    daily = "mart_daily_sales_item_day"
    profit = "mart_order_profit_sku_day"
    db.execute(
        text(f"""UPDATE {daily} SET wfs_fee_expected_unit_amount=3.45,
        calculation_warnings_json='["keep"]'""")
    )
    if other:
        db.execute(
            text(f"""UPDATE {daily} SET cost_status='partial',
            missing_cost_codes_json='["purchase_cost_missing"]'""")
        )

    def read(table):
        return db.execute(
            text(f"""SELECT cost_status,missing_cost_codes_json,
            wfs_fee_total_amount,gross_profit_amount FROM {table}""")
        ).one()

    full = ([(D(10), D("8.99"))], 1, D(10))
    for pending in (True, False, True, False):
        evidence = {} if pending else {KEY: full}
        monkeypatch.setattr(lp, "load_day", lambda *a, e=evidence: e)
        change(db)
        missing = ["purchase_cost_missing"] if other else []
        status = "partial" if missing else "complete"
        summary = ["daily_sales_cost_incomplete"] if missing else []
        assert read(daily) == (status, missing, D("44.50"), 20)
        assert read(profit) == (status, summary, D("44.50"), 20)
        warnings = db.scalar(text(f"SELECT calculation_warnings_json FROM {daily}"))
        assert warnings == ["keep"]
        for table in (daily, profit):
            db.execute(text(f"UPDATE {table} SET updated_at=NULL"))
        change(db)
        for table in (daily, profit):
            assert db.scalar(text(f"SELECT updated_at FROM {table}")) is None


def test_cost_state_rollup_includes_untouched_sibling(request, monkeypatch):
    db = request.getfixturevalue("pg_db")
    observe(db, DAY, "3.45", "3.45")
    db.execute(
        text("""UPDATE mart_daily_sales_item_day SET wfs_fee_expected_unit_amount=3.45,
        cost_status='partial',missing_cost_codes_json='["wfs_order_price_pending"]';
        INSERT INTO mart_daily_sales_item_day
        (id,item_id,msku,cost_status,missing_cost_codes_json,gross_profit_amount)
        VALUES (2,'j','other','missing','["storage_fee_missing"]',0)""")
    )
    monkeypatch.setattr(lp, "load_day", lambda *a: {KEY: ([(10, D("8.99"))], 1, D(10))})
    change(db)
    assert db.execute(
        text("""SELECT cost_status,missing_cost_codes_json
        FROM mart_daily_sales_item_day ORDER BY id""")
    ).all() == [("complete", []), ("missing", ["storage_fee_missing"])]
    assert db.execute(
        text("""SELECT cost_status,missing_cost_codes_json
        FROM mart_order_profit_sku_day""")
    ).one() == ("partial", ["daily_sales_cost_incomplete"])


def test_cost_state_repair_without_price_change(request, monkeypatch):
    from .test_wfs_v12 import selected

    db = request.getfixturevalue("pg_db")
    observe(db, DAY, "3.45", "3.45")
    db.execute(text("UPDATE mart_daily_sales_item_day SET wfs_fee_expected_unit_amount=3.45"))
    monkeypatch.setattr(lp, "load_day", lambda *a: {KEY: ([(10, D("8.99"))], 1, D(10))})
    change(db)
    assert selected(db) == 0
    db.execute(
        text("""UPDATE mart_daily_sales_item_day SET cost_status='partial',
        missing_cost_codes_json='["wfs_order_price_pending"]',
        calculation_warnings_json='["wfs_order_price_pending"]'""")
    )
    assert selected(db) == 1
    change(db)
    assert selected(db) == 0
    db.execute(
        text("""UPDATE mart_order_profit_sku_day SET cost_status='partial',
        missing_cost_codes_json='["daily_sales_cost_incomplete"]'""")
    )
    change(db)
    assert db.execute(
        text("""SELECT cost_status,missing_cost_codes_json,gross_profit_amount
        FROM mart_order_profit_sku_day""")
    ).one() == ("complete", [], 20)


def test_pause_before_claiming_intents_and_work(request, monkeypatch):
    from sqlalchemy.orm import Session

    from app.modules.base_data_linkage import dispatch, task_center
    from app.modules.base_data_linkage import queue as q

    db = request.getfixturevalue("pg_db")
    db.execute(text("SET LOCAL search_path=pg_temp"))
    q.change_intents.create(db)
    q.recalc_work.create(db)
    with Session(bind=db, join_transaction_mode="create_savepoint") as session:
        for kind in ("wfs_rate", "sku_identity"):
            iid = q.record_intent(
                session,
                source_account_ref="a",
                source_kind=kind,
                source_event_key=kind,
                old_scope=None,
                new_scope=q.ImpactScope(date_from=DAY),
            )
            q._upsert_work_scopes(
                session, "a", "operating_day", [f"{DAY}:{iid}"], iid, q._now(session)
            )
        for period, general, source in [
            (False, False, None),
            (False, True, "sku_identity"),
            (True, False, "wfs_rate"),
        ]:
            monkeypatch.setattr(policy, "OPERATING_LINKAGE_RELEASED", general)
            monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", period)
            assert (task_center.ready_processor() is not None) == bool(source)
            assert dispatch.queue_counts(session, "a")["queued"] == (2 if source else 0)
            for name in ("intent", "work"):
                claim = q.claim_next(session, queue=name, source_account_ref="a")
                if source is None:
                    assert claim is None
                    continue
                assert claim.attempt == 1
                payload = q.read_claim(session, claim)
                iid = payload["last_intent_id"] if name == "work" else claim.row_id
                t = q.change_intents
                assert (
                    session.scalar(
                        t.select().with_only_columns(t.c.source_kind).where(t.c.id == iid)
                    )
                    == source
                )
                assert q.claim_next(session, queue=name, source_account_ref="a") is None
                q.finish(session, claim)


def test_listing_change_preserves_unresolved_sales(request, monkeypatch):
    from app.modules.base_data_linkage import queue as q
    from app.modules.base_data_linkage import scoped

    db = request.getfixturevalue("pg_db")
    monkeypatch.setattr(policy, "OPERATING_LINKAGE_RELEASED", True)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", False)
    monkeypatch.setattr(scoped, "period_rates", lambda *a: pytest.fail("WFS paused"))
    db.execute(
        text("""create temp table dim_walmart_listings (source_account_ref text,store_id text,
        item_id text,msku text,local_sku text)""")
    )
    old = dict(
        q.ImpactScope(store_ids=("s",), item_ids=("i",), sku_aliases=("k",)).payload(), msku="m"
    )
    p = dict(source_account_ref="a", source_kind="sku_identity", old_scope=old, new_scope=None)

    def read():
        return [
            db.execute(text(f"select * from {table}")).one()
            for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day")
        ]

    original = read()
    for ms, sku in [(None, None), ("other", "changed"), ("m", None), ("m", " ")]:
        db.execute(text("delete from dim_walmart_listings"))
        if ms:
            db.execute(
                text("insert into dim_walmart_listings values ('a','s','i',:ms,:sku)"),
                dict(ms=ms, sku=sku),
            )
        scoped.replay(db, dict(p, new_scope=dict(old, msku=ms) if ms else None), DAY)
        assert read() == original
    db.execute(text("delete from dim_walmart_listings"))
    db.execute(
        text(
            "insert into dim_walmart_listings values ('a','s','i','m','new'),"
            "('b','s','i','m','wrong')"
        )
    )
    query = text(
        "select k.local_sku,l.mapped from mart_daily_sales_item_day k " + scoped.LISTING_MAPPING
    )
    assert db.execute(query).one() == ("k", "new")
    db.execute(text("insert into dim_walmart_listings values ('a','s','i','m','double')"))
    scoped.replay(db, p, DAY)
    assert read() == original


@pytest.fixture
def sku_db(monkeypatch):
    import os

    from sqlalchemy.orm import Session

    from app.modules.base_data_linkage import queue as q
    from app.modules.integration_sync.data_pages_mart_invariants import DAILY_TABLE, ORDER_TABLE

    from ._private_pg import private_engine

    if not os.getenv("WFS_TEST_CLUSTER"):
        pytest.skip("disposable PostgreSQL cluster required")
    monkeypatch.setattr(policy, "OPERATING_LINKAGE_RELEASED", True)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", False)
    engine = private_engine()
    try:
        with engine.connect() as cx, cx.begin() as outer:
            for table in (q.change_intents, q.recalc_work):
                table.create(cx)
            for table in (DAILY_TABLE, ORDER_TABLE):
                fields = ", ".join(
                    f"{c.name} {c.type.compile(dialect=cx.dialect)}" for c in table.columns
                )
                cx.exec_driver_sql(f"CREATE TEMP TABLE {table.name} ({fields}, PRIMARY KEY(id))")
            with Session(cx, join_transaction_mode="create_savepoint") as db:
                yield db
            outer.rollback()
    finally:
        engine.dispose()


def test_sku_capture_technical_profile_and_all_history(sku_db):
    from pathlib import Path
    from runpy import run_path
    from time import perf_counter

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.modules.base_data_linkage import dispatch, scoped
    from app.modules.base_data_linkage.task_center import batch_terminal

    db = sku_db
    sql = db.connection().exec_driver_sql
    root = Path(__file__).resolve().parents[3] / "alembic/versions"
    old = run_path(str(root / "20261226_0157_base_data_capture.py"))
    new = run_path(str(root / "20261229_0160_sku_capture.py"))
    for key in ("SCOPE_SQL", "EMIT_SQL", "ROW_SCOPE_SQL", "CAPTURE_SQL"):
        sql(old[key])
    sql("""CREATE TABLE products(id uuid,sku text,deleted_at timestamptz);
        CREATE TABLE dwd_lingxing_sku_identity_index(id uuid,source_account_ref text,
            lingxing_sku_code text,product_id uuid,mapping_status text,is_active boolean);
        CREATE TABLE dwd_lingxing_sku_product_info_current(identity_id uuid,source_account_ref text,
            lingxing_sku_code text,source_snapshot_id uuid,business_hash text,
            owner_uid text,owner_name text,product_developer_name text,
            purchase_cost_cny numeric,us_first_leg_cost numeric);
        CREATE TABLE dwd_lingxing_sku_global_tags(source_snapshot_id uuid,ordinal int,id uuid,
            global_tag_id text,tag_name text,color text);
        CREATE TABLE mart_listing_management_current(id uuid,local_sku text,source_account_ref text,
            product_tags_json jsonb,product_tags_match_status text);
        INSERT INTO dwd_lingxing_sku_identity_index
            SELECT gen_random_uuid(),'a','sku'||i,NULL,NULL,true FROM generate_series(1,2262) i;
        INSERT INTO dwd_lingxing_sku_product_info_current
            SELECT id,'a',lingxing_sku_code,gen_random_uuid(),'h',NULL,'old','dev',28.57,11
            FROM dwd_lingxing_sku_identity_index;
        CREATE TRIGGER trg_base_data_capture AFTER UPDATE ON dwd_lingxing_sku_product_info_current
            FOR EACH ROW EXECUTE FUNCTION public.base_linkage_capture_row();
        ALTER TABLE dwd_lingxing_sku_product_info_current DISABLE TRIGGER trg_base_data_capture;
        INSERT INTO mart_listing_management_current VALUES(gen_random_uuid(),'SKU1','a',NULL,NULL);
        INSERT INTO mart_daily_sales_item_day(id,source_account_ref,business_date_la,
            local_sku,gross_profit_amount,owner_ref)
            SELECT gen_random_uuid(),ac,date '2020-01-01'+i,'SKU1',10,'old'
            FROM generate_series(0,129) i CROSS JOIN (values('a'),('b')) s(ac)""")
    with Operations.context(MigrationContext.configure(db.connection())):
        new["upgrade"]()
    assert (
        sql("SELECT tgenabled FROM pg_trigger WHERE tgname='trg_base_data_capture'").scalar_one()
        == "D"
    )
    sql("ALTER TABLE dwd_lingxing_sku_product_info_current ENABLE TRIGGER trg_base_data_capture")
    start = perf_counter()
    assert (
        sql(
            "UPDATE dwd_lingxing_sku_product_info_current SET source_snapshot_id=gen_random_uuid()"
        ).rowcount
        == 2262
    )
    assert sql("SELECT count(*) FROM gov_base_data_change_intents").scalar_one() == 0
    print("BENCH publication 2262 unchanged", round(perf_counter() - start, 3), "s")
    sql("""INSERT INTO dwd_lingxing_sku_global_tags SELECT source_snapshot_id,1,gen_random_uuid(),
        'tag1','New','red' FROM dwd_lingxing_sku_product_info_current
        WHERE lingxing_sku_code='sku1'""")

    def change(field):
        db.execute(
            text(
                f"UPDATE dwd_lingxing_sku_product_info_current SET {field} "
                "WHERE lingxing_sku_code='sku1'"
            )
        )

    def run():
        result = dispatch.drain_batch(
            db,
            account="a",
            process=scoped.process,
            progress=lambda *a: None,
            fence=lambda: None,
            limit=1,
        )
        assert result.succeeded == 1 and batch_terminal(result) == ("succeeded", None, None)

    change("owner_name='new',business_hash='h2'")
    assert sql("SELECT source_kind FROM gov_base_data_change_intents").scalar_one() == "sku_profile"
    run()
    assert (
        db.scalar(
            text(
                "SELECT count(*) FROM mart_daily_sales_item_day "
                "WHERE owner_ref=CASE WHEN source_account_ref='a' THEN 'new' ELSE 'old' END "
                "AND gross_profit_amount=10"
            )
        )
        == 260
    )
    assert (
        db.scalar(
            text("SELECT product_tags_json->0->>'label' FROM mart_listing_management_current")
        )
        == "New"
    )
    assert (
        db.execute(text("SELECT target_kind FROM gov_base_data_recalc_work")).scalar_one()
        == "product_current"
    )
    for field in ("us_first_leg_cost=48.48", "purchase_cost_cny=30"):
        change(field)
        for _ in range(3):
            run()
    assert db.execute(
        text("""SELECT count(*),count(distinct left(scope_key,10)),min(left(scope_key,10))
        FROM gov_base_data_recalc_work WHERE target_kind='operating_day'""")
    ).one() == (260, 130, "2020-01-01")
    with Operations.context(MigrationContext.configure(db.connection())):
        new["downgrade"]()
    change("source_snapshot_id=gen_random_uuid()")
    assert (
        db.scalar(text("SELECT count(*) FROM gov_base_data_change_intents WHERE status='queued'"))
        == 1
    )


def seed_cost_work(db, monkeypatch, count):
    from datetime import date

    from app.modules.base_data_linkage import queue as q
    from app.modules.base_data_linkage import scoped
    from app.modules.product_management.models import ProductPricingRuleVersion

    day = date(2020, 1, 1)
    calls = []

    cx = db.connection()
    rule = ProductPricingRuleVersion.__table__
    columns = ", ".join(f"{c.name} {c.type.compile(dialect=cx.dialect)}" for c in rule.columns)
    cx.exec_driver_sql(f"CREATE TEMP TABLE {rule.name} ({columns})")
    cx.exec_driver_sql("""
        CREATE TEMP TABLE fact_lingxing_fx_rate(rate_month text,currency_code text,my_rate numeric);
        INSERT INTO fact_lingxing_fx_rate VALUES('2020-01','USD',6.6);
        CREATE TEMP TABLE products(id uuid,sku text,deleted_at timestamp);
        CREATE TEMP TABLE dwd_lingxing_sku_product_images(source_snapshot_id uuid);
        CREATE TEMP TABLE dwd_lingxing_sku_identity_index(
            id uuid, product_id uuid, source_account_ref text, lingxing_sku_code text,
            mapping_status text, updated_at timestamp, is_active bool);
        CREATE TEMP TABLE dwd_lingxing_sku_product_info_current(
            identity_id uuid, source_account_ref text, lingxing_sku_code text, owner_name text,
            owner_uid text, purchase_cost_currency_code text, purchase_cost_cny numeric,
            us_first_leg_cost numeric, us_first_leg_currency text, product_gross_weight_g numeric,
            package_length_cm numeric, package_width_cm numeric, package_height_cm numeric,
            source_observed_at timestamp, source_snapshot_id uuid);
    """)
    db.execute(
        text("""INSERT INTO dwd_lingxing_sku_identity_index
        SELECT gen_random_uuid(),NULL,'a','sku'||i,'confirmed',now(),true
        FROM generate_series(1,:n) i"""),
        dict(n=count),
    )
    db.execute(
        text("""INSERT INTO dwd_lingxing_sku_product_info_current
        SELECT id,'a',lingxing_sku_code,'owner',NULL,'CNY',28.57,48.48,'CNY',800,16,13,13,
        now(),gen_random_uuid() FROM dwd_lingxing_sku_identity_index""")
    )
    load = scoped.v.load_daily_sales_costs

    def costs(session, *, source_account_ref, business_date, sku_keys):
        assert source_account_ref == "a" and business_date == day
        calls.append(len(sku_keys))
        return load(
            session,
            source_account_ref=source_account_ref,
            business_date=business_date,
            sku_keys=sku_keys,
        )

    monkeypatch.setattr(scoped.v, "load_daily_sales_costs", costs)
    db.execute(
        text("""INSERT INTO mart_daily_sales_item_day(id,source_account_ref,business_date_la,
        platform_code,store_id,item_id,msku,local_sku,gross_sales_qty,gross_sales_amount,gross_order_count,
        sales_qty,sales_amount,order_count,sample_qty,sample_amount,return_qty,refund_amount,
        commission_rate,commission_fee_amount,purchase_cost_total_usd,first_leg_cost_total_usd,
        storage_fee_total_amount,cost_quantity,wfs_fee_source,wfs_fee_total_amount,wfs_fee_unit_amount,
        wfs_fee_expected_unit_amount,wfs_low_price_surcharge_amount,calculation_warnings_json,
        source_lineage_json,missing_cost_codes_json,cost_status,gross_profit_amount,ad_spend_amount,
        sem_ad_spend_amount,refund_currency_code)
        SELECT gen_random_uuid(),ac,:day,'10008','s','i'||i,'m'||i,'sku'||i,2,40,2,
            2,40,2,0,0,0,0,.10,4,1,1,0,2,'product_management',6,3,3,0,
            '[]','{}','[]','complete',28,0,0,'USD'
        FROM generate_series(1,:n) i CROSS JOIN (values('a'),('b')) s(ac)"""),
        dict(day=day, n=count),
    )
    for identity, key in db.execute(
        text("SELECT id,lingxing_sku_code FROM dwd_lingxing_sku_identity_index")
    ).all():
        uid = q.record_intent(
            db,
            source_account_ref="a",
            source_kind="sku_detail",
            source_event_key=key,
            old_scope=None,
            new_scope=q.ImpactScope(sku_aliases=(key,), identity_ids=(str(identity),)),
        )
        q._upsert_work_scopes(db, "a", "operating_day", [f"{day}:{uid}"], uid, q._now(db))
    db.execute(q.change_intents.update().values(status="done"))
    db.commit()
    return calls


def drain_sku(db, progress, limit=1):
    from app.modules.base_data_linkage import dispatch, scoped

    return dispatch.drain_batch(
        db,
        account="a",
        process=scoped.process,
        progress=lambda *p: progress.append(p),
        fence=lambda: None,
        limit=limit,
    )


def test_sku_replay_batch_performance_and_idempotence(sku_db, monkeypatch):
    from time import perf_counter

    from sqlalchemy import event

    from app.modules.base_data_linkage import sku_batch, task_center

    db = sku_db
    count = 100
    calls = seed_cost_work(db, monkeypatch, count)

    def snapshot():
        return db.execute(
            text("""SELECT d.local_sku,d.purchase_cost_total_usd,d.first_leg_cost_total_usd,
            d.gross_profit_amount,p.gross_profit_amount,d.cost_status,p.cost_status,
            d.purchase_cost_actual_total_usd,d.first_leg_cost_unit_cny
            FROM mart_daily_sales_item_day d JOIN mart_order_profit_sku_day p USING
            (source_account_ref,business_date_la,local_sku) ORDER BY 1""")
        ).all()

    def measure(size):
        monkeypatch.setattr(sku_batch, "MAX_GROUP", size)
        statements = []

        def observe(*a):
            statements.append(1)

        progress = []
        calls.clear()
        event.listen(db.get_bind(), "before_cursor_execute", observe)
        start = perf_counter()
        try:
            while len(progress) < count:
                result = drain_sku(db, progress, limit=4)
                assert result.succeeded and not result.errors and not result.failed
                assert task_center.batch_terminal(result)[0] == "succeeded"
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", observe)
        assert len({p[0].row_id for p in progress if p[1] and p[2] == "done"}) == count
        assert result.queued == result.running == 0
        print(
            "BENCH cost work",
            count,
            "batch",
            size,
            "SQL",
            len(statements),
            "loads",
            len(calls),
            "seconds",
            round(perf_counter() - start, 3),
        )
        return len(statements)

    cx = db.get_bind()
    db.commit()
    trial = cx.begin_nested()
    single = measure(1)
    expected = snapshot()
    assert len(expected) == count and calls == [1] * count
    assert all(
        r[3] == r[4] and r[5] == r[6] and r[7] is None and r[8] == D("48.48") for r in expected
    )
    db.commit()
    trial.rollback()
    batched = measure(20)
    assert calls == [20] * 5 and batched < single / 2
    assert snapshot() == expected
    assert (
        db.scalar(
            text(
                "SELECT count(*) FROM mart_daily_sales_item_day "
                "WHERE source_account_ref='b' AND gross_profit_amount=28"
            )
        )
        == count
    )
    db.execute(text("CREATE TEMP TABLE writes(id uuid)"))
    db.execute(
        text("""CREATE FUNCTION pg_temp.observe_write() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN INSERT INTO writes VALUES(NEW.id); RETURN NEW; END $$""")
    )
    db.execute(
        text("""CREATE TRIGGER detect_write AFTER UPDATE ON mart_daily_sales_item_day
        FOR EACH ROW EXECUTE FUNCTION pg_temp.observe_write()""")
    )
    db.execute(
        text("UPDATE gov_base_data_recalc_work SET attempts=0,status='queued',finished_at=NULL")
    )
    measure(20)
    assert db.scalar(text("SELECT count(*) FROM writes")) == 0
    assert snapshot() == expected


def test_sku_batch_bad_peer_and_sync_contention(sku_db, monkeypatch):
    from app.modules.base_data_linkage import sku_batch, task_center

    db = sku_db
    seed_cost_work(db, monkeypatch, 3)
    progress = []
    with db.get_bind().engine.connect() as other:
        other.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('data-pages-sem-mart:a',0))")
        )
        sku_batch.acquire(db, "b")
        result = drain_sku(db, progress)
        assert result.queued == 3 and result.attempted == result.errors == 0 and not progress
        assert result.lock_wait
        report = task_center._batch_report(result, db.scalar(text("select now()")), {})
        assert report[:4] == ("succeeded", None, None, "BASE_LINKAGE_LOCK_WAIT")
        assert db.scalar(text("SELECT sum(attempts) FROM gov_base_data_recalc_work")) == 0
    db.execute(text("UPDATE gov_base_data_recalc_work SET not_before=now()"))
    db.execute(
        text("""UPDATE mart_daily_sales_item_day SET purchase_cost_actual_total_usd=123
        WHERE source_account_ref='a' AND local_sku='sku2'""")
    )
    result = drain_sku(db, progress, limit=3)
    assert result.succeeded == 2 and result.errors == 1 and result.queued == 1
    assert task_center.batch_terminal(result)[1] == "BASE_LINKAGE_QUEUE_ERRORS"
    assert db.scalar(text("SELECT count(*) FROM mart_order_profit_sku_day")) == 2
    assert (
        db.scalar(
            text(
                "SELECT gross_profit_amount FROM mart_daily_sales_item_day "
                "WHERE source_account_ref='a' AND local_sku='sku2'"
            )
        )
        == 28
    )


def test_sku_batch_wfs_priority_and_paused_gate(sku_db, monkeypatch):
    from datetime import date

    from app.modules.base_data_linkage import queue as q
    from app.modules.base_data_linkage import scoped

    db = sku_db
    calls = seed_cost_work(db, monkeypatch, 2)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", True)
    original = scoped.replay
    seen = []

    def observe(db, intent, day):
        if intent["source_kind"] == "wfs_rate":
            seen.append(day)
            return
        original(db, intent, day)

    monkeypatch.setattr(scoped, "replay", observe)
    progress = []
    for active in (True, False):
        monkeypatch.setattr(policy, "OPERATING_LINKAGE_RELEASED", active)
        uid = q.record_intent(
            db,
            source_account_ref="a",
            source_kind="wfs_rate",
            source_event_key=f"wfs-{active}",
            old_scope=None,
            new_scope=q.ImpactScope(date_from=date(2020, 1, 1)),
        )
        q._upsert_work_scopes(db, "a", "operating_day", [f"2020-01-01:{uid}"], uid, q._now(db))
        db.execute(
            q.change_intents.update().where(q.change_intents.c.id == uid).values(status="done")
        )
        result = drain_sku(db, progress)
        assert result.succeeded == 1 and result.queued == (2 if active else 0)
        assert not calls
    assert seen == [date(2020, 1, 1)] * 2
    assert drain_sku(db, progress).attempted == 0
    assert (
        db.scalar(text("SELECT count(*) FROM gov_base_data_recalc_work WHERE status='queued'")) == 2
    )


def test_sku_batch_clears_wfs_pending_without_repeated_writes(sku_db, monkeypatch):
    from app.modules.base_data_linkage import scoped

    db = sku_db
    seed_cost_work(db, monkeypatch, 2)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", True)
    monkeypatch.setattr(scoped, "period_rates", lambda *args: {})
    monkeypatch.setattr(lp, "load_day", lambda *args: {})
    db.execute(
        text("""UPDATE mart_daily_sales_item_day SET wfs_fee_currency_code='USD',
        sales_currency_code='USD',wfs_fee_expected_total_amount=6 WHERE source_account_ref='a'""")
    )
    assert drain_sku(db, []).succeeded == 2

    def read():
        return db.execute(
            text("""SELECT d.id,d.ctid,p.id,d.cost_status,p.cost_status,
            d.missing_cost_codes_json,d.source_lineage_json->'wfs_order_surcharge_v1'->>'state',
            d.gross_profit_amount,p.gross_profit_amount FROM mart_daily_sales_item_day d
            JOIN mart_order_profit_sku_day p USING(source_account_ref,business_date_la,local_sku)
            ORDER BY d.id""")
        ).all()

    before = read()
    assert len(before) == 2
    for r in before:
        assert tuple(r[3:7]) == ("complete", "complete", [], lp.DAILY)
        assert r[7] == r[8] and r[7] is not None
    db.execute(
        text("UPDATE gov_base_data_recalc_work SET attempts=0,status='queued',finished_at=NULL")
    )
    assert drain_sku(db, []).succeeded == 2
    assert read() == before
    db.execute(text("UPDATE mart_order_profit_sku_day SET cost_status='partial'"))
    db.execute(
        text("UPDATE gov_base_data_recalc_work SET attempts=0,status='queued',finished_at=NULL")
    )
    assert drain_sku(db, []).succeeded == 2
    assert all(r[4] == "complete" for r in read())


def requeue_sku_work(db):
    db.execute(
        text("UPDATE gov_base_data_recalc_work SET attempts=0,status='queued',finished_at=NULL")
    )
    db.commit()


@pytest.mark.parametrize("extra", [0, 1])
@pytest.mark.parametrize("charge", ["3.00", "2.65"])
def test_sku_cost_after_wfs_recovery(sku_db, monkeypatch, extra, charge):
    from datetime import date

    from app.modules.base_data_linkage import scoped
    from app.modules.warehouse_wfs import rate_replay

    db = sku_db
    seed_cost_work(db, monkeypatch, 2)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", True)
    monkeypatch.setattr(lp, "load_day", lambda *args: {})
    db.connection().exec_driver_sql("""
    CREATE TEMP TABLE ops_wfs_operating_rates(source_account_ref text,store_id text,
        item_id text,msku text,sale_day date,charged_base numeric,standard_base numeric,
        low_price_applicable boolean);
    INSERT INTO ops_wfs_operating_rates VALUES ('a','s','i1','m1','2019-12-31',5,3,true),
        ('a','s','i2','m2','2019-12-31',5,3,true),('a','s','i2','m2','2020-01-01',3,3,true);
    UPDATE mart_daily_sales_item_day SET
        source_lineage_json=jsonb_build_object('wfs_protected_base_usd','5',
                                                'wfs_period_nonstandard',false),
        wfs_fee_source='wfs_anomaly_period',wfs_fee_currency_code='USD',sales_currency_code='USD',
        wfs_fee_expected_total_amount=6,wfs_fee_total_amount=11,wfs_fee_unit_amount=5.5,
        wfs_low_price_surcharge_amount=1,gross_profit_amount=23 WHERE source_account_ref='a';
    """)
    db.execute(
        text("UPDATE ops_wfs_operating_rates SET charged_base=:fee WHERE sale_day='2020-01-01'"),
        dict(fee=charge),
    )
    if not extra:
        db.execute(
            text("""UPDATE mart_daily_sales_item_day SET wfs_fee_total_amount=10,
            wfs_fee_unit_amount=5,wfs_low_price_surcharge_amount=0,gross_profit_amount=24
            WHERE source_account_ref='a'""")
        )
    day = date(2020, 1, 1)
    db.execute(
        text(scoped.ROLL),
        dict(account="a", day=day, keys=["sku1", "sku2"], runner="audit", now=scoped.v._now()),
    )
    rate_replay.replay_wfs(
        db,
        "a",
        day,
        "k.source_account_ref=:account and k.business_date_la=:day" + rate_replay.DAY_FILTER,
        dict(account="a", day=day, eps=scoped.EPSILON),
        scoped.period_rates(db, "a", day, True),
    )
    db.commit()

    def fees():
        return db.execute(
            text("""SELECT d.local_sku,d.wfs_fee_source,d.wfs_fee_total_amount,
            p.wfs_fee_total_amount,d.wfs_low_price_surcharge_amount
            FROM mart_daily_sales_item_day d JOIN mart_order_profit_sku_day p
            USING(source_account_ref,business_date_la,local_sku)
            WHERE d.source_account_ref='a' ORDER BY 1""")
        ).all()

    expected = [
        ("sku1", "wfs_anomaly_period", 10, 10, 0),
        ("sku2", "product_management", 6, 6, 0),
    ]
    assert fees() == expected
    for _ in range(2):
        assert drain_sku(db, []).succeeded == 2
        assert fees() == expected
        assert db.execute(
            text("""SELECT wfs_fee_expected_unit_amount,first_leg_cost_unit_cny,
            gross_profit_amount FROM mart_daily_sales_item_day WHERE source_account_ref='a'
            AND local_sku='sku2'""")
        ).one() == (3, D("48.48"), D("6.6467"))
        requeue_sku_work(db)


def test_sku_booked_refunds_and_missing_evidence(sku_db, monkeypatch):
    db = sku_db
    seed_cost_work(db, monkeypatch, 3)
    db.execute(
        text("""UPDATE mart_daily_sales_item_day SET
        refund_amount=CASE WHEN local_sku='sku1' THEN 3 END,
        refund_currency_code=CASE WHEN local_sku='sku1' THEN 'USD' END,
        return_qty=CASE WHEN local_sku='sku3' THEN 1 ELSE 0 END
        WHERE source_account_ref='a'""")
    )
    db.commit()
    assert drain_sku(db, []).succeeded == 3
    rows = db.execute(
        text("""SELECT d.local_sku,d.refund_amount,d.refund_currency_code,
        d.commission_fee_amount,d.gross_profit_amount,p.gross_profit_amount,
        d.first_leg_cost_total_usd,p.purchase_cost_total_usd,d.missing_cost_codes_json
        FROM mart_daily_sales_item_day d JOIN mart_order_profit_sku_day p
        USING(source_account_ref,business_date_la,local_sku)
        WHERE d.source_account_ref='a' ORDER BY 1""")
    ).all()
    assert all(r[6:8] == (D("14.6909"), D("8.6576")) for r in rows)
    assert rows[0][1:6] == (3, "USD", 4, D("-1.2533"), D("-1.2533"))
    assert rows[1][1:6] == (None, None, 4, D("1.7467"), D("1.7467"))
    assert rows[2][1:6] == (None, None, 4, None, None)
    assert rows[2][-1] == ["refund_amount_missing"]


def test_sku_offsetting_fee_mismatch(sku_db, monkeypatch):
    db = sku_db
    seed_cost_work(db, monkeypatch, 2)
    assert drain_sku(db, []).succeeded == 2
    db.execute(
        text("""UPDATE mart_order_profit_sku_day SET
        purchase_cost_total_usd=purchase_cost_total_usd+5,
        first_leg_cost_total_usd=first_leg_cost_total_usd-5 WHERE local_sku='sku1'""")
    )

    def read():
        return db.execute(
            text("""SELECT p.id,p.purchase_cost_total_usd-d.purchase_cost_total_usd,
            p.first_leg_cost_total_usd-d.first_leg_cost_total_usd,
            p.gross_profit_amount-d.gross_profit_amount
            FROM mart_daily_sales_item_day d JOIN mart_order_profit_sku_day p
            USING(source_account_ref,business_date_la,local_sku) ORDER BY d.local_sku""")
        ).all()

    before = read()
    assert before[0][1:] == (5, -5, 0)
    requeue_sku_work(db)
    assert drain_sku(db, []).succeeded == 2
    after = read()
    assert after[0][1:] == (0, 0, 0)
    assert after[1] == before[1]


def test_sku_peer_sales_lock_retries_only_locked_row(sku_db, monkeypatch):
    from sqlalchemy.orm import Session

    from app.modules.base_data_linkage import queue as q
    from app.modules.integration_sync.data_pages_mart_invariants import DAILY_TABLE, ORDER_TABLE

    # Committed tables on the private cluster allow a second real transaction
    # to lock the sales row. The test fixture's temp tables aren't shared.
    engine = sku_db.get_bind().engine
    with engine.begin() as cx:
        cx.exec_driver_sql("CREATE SCHEMA locked_peer")
        cx.exec_driver_sql("SET LOCAL search_path=locked_peer")
        for table in (q.change_intents, q.recalc_work):
            table.create(cx)
        for table in (DAILY_TABLE, ORDER_TABLE):
            fields = ", ".join(
                f"{c.name} {c.type.compile(dialect=cx.dialect)}" for c in table.columns
            )
            cx.exec_driver_sql(f"CREATE TABLE {table.name} ({fields},PRIMARY KEY(id))")
    with engine.connect() as conn, Session(conn) as db:
        db.execute(text("SET search_path TO locked_peer,public"))
        seed_cost_work(db, monkeypatch, 2)
        db.execute(
            text("""UPDATE gov_base_data_recalc_work w SET not_before=now()-
            CASE WHEN i.source_event_key='sku1' THEN interval '10 seconds'
            ELSE interval '5 seconds' END FROM gov_base_data_change_intents i
            WHERE i.id=w.last_intent_id""")
        )
        db.commit()
        with engine.connect() as other:
            other.exec_driver_sql("""SELECT id FROM locked_peer.mart_daily_sales_item_day
                WHERE source_account_ref='a' AND local_sku='sku2' FOR UPDATE""").one()
            result = drain_sku(db, [])
            assert result.succeeded == 1 and result.errors == 0
            result = drain_sku(db, [])
            assert result.attempted == result.errors == 0
            assert db.execute(
                text("""SELECT i.source_event_key,w.status,w.attempts,
                w.last_error_code,w.not_before>now() FROM gov_base_data_recalc_work w
                JOIN gov_base_data_change_intents i ON i.id=w.last_intent_id ORDER BY 1""")
            ).all() == [("sku1", "done", 1, None, False), ("sku2", "queued", 0, None, True)]
        db.execute(
            text("UPDATE gov_base_data_recalc_work SET not_before=now() WHERE status='queued'")
        )
        db.commit()
        assert drain_sku(db, []).succeeded == 1
        assert db.scalar(text("SELECT count(*) FROM mart_order_profit_sku_day")) == 2
        db.execute(text("RESET search_path"))
        db.commit()


def test_sku_all_history_writes_at_sale_month_rate(sku_db, monkeypatch):
    from app.modules.base_data_linkage import dispatch, scoped
    from app.modules.base_data_linkage import queue as q

    db = sku_db
    loader = scoped.v.load_daily_sales_costs
    seed_cost_work(db, monkeypatch, 2)
    monkeypatch.setattr(scoped.v, "load_daily_sales_costs", loader)
    db.connection().exec_driver_sql("""
        INSERT INTO mart_daily_sales_item_day
        SELECT (jsonb_populate_record(NULL::mart_daily_sales_item_day,
            to_jsonb(d)||jsonb_build_object('id',gen_random_uuid(),
                'business_date_la',d.business_date_la+i))).*
        FROM mart_daily_sales_item_day d CROSS JOIN generate_series(1,129)i
        WHERE source_account_ref='a';
        INSERT INTO fact_lingxing_fx_rate VALUES('2020-02','USD',6.7),('2020-03','USD',6.8),
            ('2020-04','USD',6.9),('2020-05','USD',7.0);
        CREATE TEMP TABLE mart_listing_management_current(id uuid,local_sku text,
            source_account_ref text,product_tags_json jsonb,product_tags_match_status text);
        CREATE TEMP TABLE dwd_lingxing_sku_global_tags(source_snapshot_id uuid,ordinal int,
            id uuid,global_tag_id text,tag_name text,color text);
        DELETE FROM gov_base_data_recalc_work;
        UPDATE gov_base_data_change_intents SET status='queued';
    """)
    db.commit()
    for _ in range(6):
        claim = q.claim_next(db, queue="intent", source_account_ref="a")
        assert claim is not None
        payload = q.read_claim(db, claim)
        if scoped.process(db, claim, payload):
            q.finish(db, claim)
        else:
            dispatch.yield_intent(db, claim, payload["cursor_date"])
        db.commit()
    assert q.claim_next(db, queue="intent", source_account_ref="a") is None
    # Keep the two unrelated product projection jobs outside this replay.
    db.execute(
        text("""UPDATE gov_base_data_recalc_work SET not_before=now()+interval '1 hour'
        WHERE target_kind='product_current'""")
    )
    db.commit()
    finished = 0
    for _ in range(20):
        result = drain_sku(db, [], limit=20)
        assert not result.errors
        finished += result.succeeded
        if not result.queued or finished == 260:
            break
    assert finished == 260
    assert db.execute(
        text("""SELECT count(*),count(distinct d.business_date_la),
        count(*) FILTER(WHERE d.exchange_rate=f.my_rate AND
            d.purchase_cost_total_usd=round(57.14/f.my_rate,4) AND
            d.first_leg_cost_total_usd=round(96.96/f.my_rate,4) AND
            d.gross_profit_amount=p.gross_profit_amount AND
            p.purchase_cost_total_usd=d.purchase_cost_total_usd AND
            p.first_leg_cost_total_usd=d.first_leg_cost_total_usd)
        FROM mart_daily_sales_item_day d JOIN mart_order_profit_sku_day p
        USING(source_account_ref,local_sku,business_date_la)
        JOIN fact_lingxing_fx_rate f ON f.rate_month=to_char(d.business_date_la,'YYYY-MM')
        WHERE d.source_account_ref='a'""")
    ).one() == (260, 130, 260)


@pytest.mark.parametrize("stale", [(), (2,), (1, 2, 3), (4,), (1, 2, 3, 4)])
def test_normal_observation_is_not_a_recovery(sku_db, monkeypatch, stale):
    from dataclasses import replace

    from app.modules.base_data_linkage import scoped

    db = sku_db
    seed_cost_work(db, monkeypatch, 4)
    loader = scoped.v.load_daily_sales_costs

    def repriced(*args, **kwargs):
        return {
            name: replace(cost, wfs_fee_unit_usd=D(4))
            for name, cost in loader(*args, **kwargs).items()
        }

    monkeypatch.setattr(scoped.v, "load_daily_sales_costs", repriced)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", True)
    monkeypatch.setattr(lp, "load_day", lambda *args: {})
    # Same booked price on all rows. Only i3 follows an unresolved anomaly.
    db.connection().exec_driver_sql("""
        CREATE TEMP TABLE ops_wfs_operating_rates(source_account_ref text,store_id text,
            item_id text,msku text,sale_day date,charged_base numeric,standard_base numeric,
            low_price_applicable boolean);
        INSERT INTO ops_wfs_operating_rates
        SELECT 'a','s','i'||i,'m'||i,'2020-01-01',3,3,true FROM generate_series(1,4) i;
        INSERT INTO ops_wfs_operating_rates VALUES
            ('b','s','i1','m1','2019-12-31',5,3,true),
            ('a','s','i2','m2','2019-12-28',5,3,true),
            ('a','s','i2','m2','2019-12-31',3,3,true),
            ('a','s','i3','m3','2019-12-28',5,3,true),
            ('a','s','i4','m4','2019-12-28',5,3,true);
        UPDATE mart_daily_sales_item_day SET sales_currency_code='USD',
            wfs_fee_currency_code='USD',wfs_fee_expected_total_amount=6
            WHERE source_account_ref='a';
        UPDATE mart_daily_sales_item_day SET sales_qty=0,cost_quantity=0,sales_amount=0,
            gross_sales_qty=0,gross_sales_amount=0,commission_fee_amount=0,
            wfs_fee_total_amount=0,wfs_fee_expected_total_amount=0 WHERE local_sku='sku4'
            AND source_account_ref='a';
    """)
    if stale:
        db.execute(
            text("""UPDATE mart_daily_sales_item_day SET wfs_fee_source='wfs_anomaly_period',
                source_lineage_json=jsonb_build_object('wfs_protected_base_usd','5',
                                                        'wfs_period_nonstandard',false),
                wfs_fee_unit_amount=5,wfs_fee_total_amount=5*cost_quantity
                WHERE source_account_ref='a' AND local_sku=ANY(:skus)"""),
            dict(skus=[f"sku{i}" for i in stale]),
        )
    db.commit()
    first = None
    for attempt in range(3):
        if attempt:
            requeue_sku_work(db)
        result = drain_sku(db, [])
        assert result.succeeded == 4 and not result.errors
        rows = db.execute(
            text("""SELECT d.local_sku,d.wfs_fee_expected_unit_amount,d.wfs_fee_total_amount,
                p.wfs_fee_total_amount AS sku_fee,d.gross_profit_amount,
                p.gross_profit_amount AS profit,
                d.wfs_fee_source,d.wfs_low_price_surcharge_amount,d.gross_margin,p.gross_margin,
                d.roi,p.roi,d.wfs_fee_expected_total_amount,d.wfs_fee_unit_amount,
                d.source_lineage_json->>'wfs_protected_base_usd' AS protected_base
                FROM mart_daily_sales_item_day d JOIN mart_order_profit_sku_day p
                USING(source_account_ref,business_date_la,local_sku)
                WHERE d.source_account_ref='a' ORDER BY 1""")
        ).all()
        assert [tuple(r[:4]) for r in rows] == [
            ("sku1", 4, 8, 8),
            ("sku2", 4, 8, 8),
            ("sku3", 3, 6, 6),
            ("sku4", 4, 0, 0),
        ]
        for r in rows:
            assert r.profit is not None and r.gross_profit_amount == r.profit
            assert r.wfs_fee_source == "product_management"
            assert r.wfs_low_price_surcharge_amount == 0
            assert r.wfs_fee_expected_total_amount == r.sku_fee
            assert r.wfs_fee_unit_amount == r.wfs_fee_expected_unit_amount
            assert r.protected_base is None
        assert rows[2].profit - rows[1].profit == 2
        assert rows[3].profit == 0
        if first is None:
            first = rows
        assert rows == first


@pytest.mark.parametrize(
    "qty,sales,old,new",
    [
        (246, "2211.54", 0, 246),
        (64, "575.36", 0, 64),
        (12, "120", 6, 0),
        (3, "29.9999", 1, 3),
        (10, "100.01", 0, 0),
    ],
)
def test_daily_repair_guarded_delta(request, qty, sales, old, new):
    from app.modules.warehouse_wfs.repair_daily_average import run_day

    db = request.getfixturevalue("pg_db")
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        db.execute(
            text(f"""UPDATE {table} SET sales_qty=:n,cost_quantity=:n,sales_amount=:sales,
        wfs_fee_expected_unit_amount=3,wfs_fee_expected_total_amount=3*:n,
        wfs_fee_total_amount=3*:n+:old,wfs_low_price_surcharge_amount=:old,
        cost_status='partial',missing_cost_codes_json='["wfs_order_price_pending"]',
        calculation_warnings_json='["keep","wfs_order_price_pending"]',
        source_lineage_json=jsonb_build_object('wfs_order_surcharge_v1',
        jsonb_build_object('state','partial','covered',cast(:old as text),
                           'units',cast(:old as text)))"""),
            dict(n=qty, sales=D(sales), old=old),
        )
    plan = run_day(db, "a", DAY)
    assert plan["fee_delta"] == new - old
    assert db.scalar(text("select updated_at from mart_daily_sales_item_day")) is None
    apply = dict(apply=True, approval="fixture", reason="regression")
    with pytest.raises(ValueError, match="STALE_PREVIEW"):
        run_day(db, "a", DAY, digest="invalid", **apply)
    run_day(db, "a", DAY, digest=plan["digest"], **apply)
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        row = db.execute(text(f"select * from {table}")).mappings().one()
        assert row["wfs_fee_total_amount"] == qty * 3 + new
        assert row["gross_profit_amount"] == 20 + old - new
        assert row["roi"] == D(20 + old - new) / 10
        assert row["wfs_low_price_surcharge_amount"] == new
        assert row["cost_status"] == "complete" and not row["missing_cost_codes_json"]
    assert db.scalar(text("select calculation_warnings_json from mart_daily_sales_item_day")) == [
        "keep"
    ]
    assert run_day(db, "a", DAY)["rows"] == 0


def test_mixed_day_statement_separate_from_operating(request, monkeypatch):
    from types import SimpleNamespace

    from app.modules.warehouse_wfs.history_fee_basis import DISPLAY_UNIT_SQL, review_days

    db = request.getfixturevalue("pg_db")
    observe(db, DAY, "3.45", "3.45")
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        db.execute(
            text(f"""UPDATE {table} SET sales_qty=3,cost_quantity=3,sales_amount=30,
        wfs_fee_expected_unit_amount=3.45,wfs_fee_expected_total_amount=10.35,
        wfs_fee_total_amount=12.35,wfs_low_price_surcharge_amount=2""")
        )
    monkeypatch.setattr(
        lp, "load_day", lambda *a: {KEY: ([(1, D(8)), (1, D(9)), (1, D(13))], 3, 3)}
    )
    change(db)
    assert db.scalar(text("SELECT wfs_fee_total_amount FROM mart_daily_sales_item_day")) == D(
        "10.35"
    )
    # The order review screen must not present the $0 daily fee as proof
    # that every order had a price of at least $10.
    display = text(f"SELECT {DISPLAY_UNIT_SQL} FROM mart_daily_sales_item_day d")
    assert db.scalar(display) is None
    assert review_days(db, "a", "s", {1: SimpleNamespace(day=DAY)})[("i", "m", DAY)] == (
        D("3.45"),
        3,
        2,
        30,
    )


def test_repair_keeps_anomaly_and_other_gaps(request):
    from app.modules.warehouse_wfs.repair_daily_average import run_day

    db = request.getfixturevalue("pg_db")
    observe(db, DAY, "5", "3.45")
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        db.execute(
            text(f"""UPDATE {table} SET wfs_fee_source='wfs_anomaly_period',
        wfs_fee_expected_unit_amount=3.45,wfs_fee_total_amount=50,wfs_low_price_surcharge_amount=0,
        cost_status='partial',missing_cost_codes_json='["other","wfs_order_price_pending"]',
        source_lineage_json='{{"wfs_protected_base_usd":"5","wfs_order_surcharge_v1":
        {{"state":"retained","units":"0","covered":"0"}}}}'""")
        )
    plan = run_day(db, "a", DAY)
    run_day(
        db, "a", DAY, apply=True, digest=plan["digest"], approval="fixture", reason="regression"
    )
    assert db.execute(
        text("""select wfs_fee_source,wfs_fee_total_amount,gross_profit_amount,
    cost_status,missing_cost_codes_json from mart_daily_sales_item_day""")
    ).one() == ("wfs_anomaly_period", 60, 10, "partial", ["other"])
    assert db.scalar(text("select charged_base from ops_wfs_operating_rates")) == 5


def test_operating_average_ignores_size_and_excludes_samples():
    row = dict(
        sales_qty=3,
        sales_amount=D("29.99"),
        cost_quantity=4,
        sample_qty=1,
        sales_currency_code="USD",
    )
    assert lp.operating(row, True)[0] == 3
    fee, proof = lp.operating(row, False)
    assert fee == 3 and lp.audit_extra(proof, fee) == 0
    assert lp.operating(dict(row, sales_qty=0, cost_quantity=1), True)[0] == 0
    assert lp.operating(dict(row, cost_quantity=5), True)[1]["state"] == "partial"


@pytest.mark.parametrize(
    "state,units,expected",
    [
        ("partial", 0, None),
        ("retained", 10, None),
        ("complete", 10, D("4.45")),
        ("complete", 0, D("3.45")),
        ("exempt", 0, D("3.45")),
        ("complete", 2, None),
    ],
)
def test_order_review_never_infers_an_order_price_from_daily_average(
    request, state, units, expected
):
    from app.modules.warehouse_wfs.history_fee_basis import DISPLAY_UNIT_SQL

    db = request.getfixturevalue("pg_db")
    db.execute(
        text("""update mart_daily_sales_item_day set wfs_fee_expected_unit_amount=3.45,
        source_lineage_json=jsonb_build_object('wfs_order_surcharge_v1',
        jsonb_build_object('state','daily_average_v1','orders',jsonb_build_object(
        'state',cast(:state as text),'units',cast(:units as text))))"""),
        dict(state=state, units=units),
    )
    assert (
        db.scalar(text(f"SELECT {DISPLAY_UNIT_SQL} FROM mart_daily_sales_item_day d")) == expected
    )


@pytest.mark.parametrize("sales,new_extra", [(100, 0), (99, 10)])
def test_legacy_inclusive_unit_repair_then_period_and_recovery(
    request, monkeypatch, sales, new_extra
):
    from app.modules.warehouse_wfs.repair_daily_average import run_day

    from .test_wfs_v12 import rebuild

    db = request.getfixturevalue("pg_db")
    monkeypatch.setattr(lp, "load_day", lambda *a: {})
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        db.execute(
            text(f"""UPDATE {table} SET sales_amount=:sales,
        wfs_fee_expected_unit_amount=3.65,wfs_fee_expected_total_amount=34.50,
        wfs_fee_total_amount=36.50,wfs_low_price_surcharge_amount=2,
        source_lineage_json=jsonb_build_object('wfs_order_surcharge_v1',
        jsonb_build_object('state','complete','units','2','covered','10'))"""),
            dict(sales=sales),
        )
    plan = run_day(db, "a", DAY)
    assert plan["fee_delta"] == new_extra - 2
    run_day(db, "a", DAY, apply=True, digest=plan["digest"], approval="fixture", reason="legacy")
    assert run_day(db, "a", DAY)["rows"] == 0

    def verify(base, source):
        total = base * 10 + new_extra
        assert db.execute(
            text("""select wfs_fee_expected_unit_amount,
        wfs_fee_expected_total_amount,wfs_fee_source,wfs_low_price_surcharge_amount,
        wfs_fee_total_amount from mart_daily_sales_item_day""")
        ).one() == (D("3.45"), D("34.5"), source, new_extra, total)
        assert db.execute(
            text("""select wfs_fee_total_amount,gross_profit_amount
        from mart_order_profit_sku_day""")
        ).one() == (total, D("56.50") - total)

    verify(D("3.45"), "product_management")
    observe(db, "2026-12-02", "5", "3.45", False)
    for _ in range(2):
        change(db)
        verify(D(5), "wfs_anomaly_period")
        previous, rates = rebuild.snapshot(db, "a", DAY)
        rebuild.verify(db, "a", DAY, previous, rates)
    observe(db, DAY, "3.45", "3.45", False)
    change(db)
    verify(D("3.45"), "product_management")


@pytest.mark.parametrize("eligibility", [False, None, True])
def test_old_exempt_paid_rows_repair_once(request, eligibility):
    from app.modules.warehouse_wfs.repair_daily_average import run_day

    db = request.getfixturevalue("pg_db")
    observe(db, DAY, "3.45", "3.45", eligibility)
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        db.execute(
            text(f"""UPDATE {table} SET wfs_fee_expected_unit_amount=3.45,
        wfs_fee_total_amount=34.50,wfs_low_price_surcharge_amount=0,
        source_lineage_json=jsonb_build_object('wfs_order_surcharge_v1',
        jsonb_build_object('state','exempt','units','0','covered','0'))""")
        )
    plan = run_day(db, "a", DAY)
    assert plan["fee_delta"] == 10
    run_day(db, "a", DAY, apply=True, digest=plan["digest"], approval="fixture", reason="exempt")
    assert run_day(db, "a", DAY)["rows"] == 0
    r = db.execute(text("select * from mart_daily_sales_item_day")).mappings().one()
    assert lp.checked_extra(r) == 10 and lp.order_proof(r)["state"] == "exempt"
    assert r["gross_profit_amount"] == 10


def test_sku_nonstandard_daily_price_independent_of_period_flag(sku_db, monkeypatch):
    from datetime import date

    from app.modules.base_data_linkage import scoped

    db = sku_db
    seed_cost_work(db, monkeypatch, 2)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", True)
    monkeypatch.setattr(lp, "load_day", lambda *a: {})
    db.connection().exec_driver_sql("""
    CREATE TEMP TABLE ops_wfs_operating_rates(source_account_ref text,store_id text,
        item_id text,msku text,sale_day date,charged_base numeric,standard_base numeric,
        low_price_applicable boolean);
    INSERT INTO ops_wfs_operating_rates VALUES ('a','s','i1','m1','2019-12-31',5,3,false),
        ('a','s','i2','m2','2019-12-31',5,3,NULL);
    UPDATE dwd_lingxing_sku_product_info_current SET package_length_cm=300;
    UPDATE mart_daily_sales_item_day SET gross_sales_amount=18,sales_amount=18,
        commission_fee_amount=1.8,wfs_fee_currency_code='USD',sales_currency_code='USD',
        wfs_fee_expected_total_amount=6 WHERE source_account_ref='a';
    """)
    costs = scoped.v.load_daily_sales_costs(
        db, source_account_ref="a", business_date=date(2020, 1, 1), sku_keys={"sku1", "sku2"}
    )
    assert len(costs) == 2 and all(c.standard_item is False for c in costs.values())
    db.commit()
    for _ in range(2):
        assert drain_sku(db, []).succeeded == 2
        rows = db.execute(
            text("""SELECT d.wfs_low_price_surcharge_amount,d.wfs_fee_total_amount,
        d.gross_profit_amount,p.gross_profit_amount FROM mart_daily_sales_item_day d
        JOIN mart_order_profit_sku_day p USING(source_account_ref,business_date_la,local_sku)
        WHERE d.source_account_ref='a'""")
        ).all()
        assert len(rows) == 2 and rows[0] == rows[1]
        assert rows[0][:2] == (2, 12) and rows[0][2] == rows[0][3] is not None
        requeue_sku_work(db)


def test_linkage_wait_history_is_account_scoped(sku_db):
    from app.modules.base_data_linkage import task_center as tc

    db = sku_db
    db.execute(
        text("""CREATE TEMP TABLE gov_integration_sync_runs (
        id int, provider text, interface_key text, source_account_ref text, finished_at timestamptz
    )""")
    )
    db.execute(
        text("""CREATE TEMP TABLE gov_integration_sync_run_events (
        run_id int, sequence_no int, event_type text, safe_details jsonb
    )""")
    )
    db.execute(
        text("""INSERT INTO gov_integration_sync_runs VALUES
        (1,'internal','baseDataOperatingLinkage','a',now()),
        (2,'internal','baseDataOperatingLinkage','b',now()),
        (3,'internal','other','a',now()),
        (4,'internal','baseDataOperatingLinkage','a',null)""")
    )
    db.execute(
        text("""INSERT INTO gov_integration_sync_run_events VALUES
        (1,1,'state_transition',null),
        (1,2,'state_transition','{"wait_alerted": true}'),
        (1,3,'dispatch_reserved',null)""")
    )
    assert tc._previous_batch(db, "a") == {"wait_alerted": True}
    assert tc._previous_batch(db, "b") == {}
    db.execute(text("UPDATE gov_integration_sync_runs SET finished_at=now() WHERE id=4"))
    assert tc._previous_batch(db, "a") == {}
