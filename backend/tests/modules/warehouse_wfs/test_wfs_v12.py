"""V12 regressions for isolated PostgreSQL only."""

import os
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace as N

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.modules.base_data_linkage import replay_guard as guard
from app.modules.integration_sync import wfs_rebuild_guard as rebuild
from app.modules.warehouse_wfs import billing_mode as bill
from app.modules.warehouse_wfs import rate_replay as replay
from app.modules.warehouse_wfs.anomaly_detection import WfsAnomalyCandidate
from app.modules.warehouse_wfs.operating_rates import active_rates, period_rates

DAY = date(2026, 12, 3)
KEY = ("s", "i", "m")
WHERE = "k.source_account_ref=:account AND k.business_date_la=:day"
ARGS = dict(account="a", day=DAY, eps=D(".0001"))


@pytest.fixture
def db(monkeypatch):
    from app.modules.base_data_linkage import release_policy

    monkeypatch.setattr(release_policy, "WFS_PERIOD_RELEASED", True)
    sock = os.getenv("WFS_EVIDENCE_TEST_SOCKET")
    loopback = os.getenv("WFS_TEST_CLUSTER")
    if loopback:
        from ._private_pg import private_engine

        engine = private_engine()
    else:
        if not sock:
            pytest.skip("private WFS test socket required")
        url = make_url(os.environ["DATABASE_URL"])
        assert url.host is None and url.database == "wfs_dev_test" and url.username == "fixture"
        assert dict(url.query) == dict(host=sock, port="55467") and Path(sock).is_absolute()
        engine = create_engine(url)
    try:
        with engine.connect() as cx:
            if not loopback:
                info = cx.execute(
                    text("""select current_user, current_database(), host(inet_server_addr()),
                    current_setting('listen_addresses'),current_setting('data_directory')""")
                ).one()
                assert tuple(info[:4]) == ("fixture", "wfs_dev_test", None, "")
                assert Path(info[4]).resolve() == Path(sock).resolve().parent / "data"
            cx.execute(text("SET LOCAL search_path=pg_temp,pg_catalog"))
            nums = (set(guard.ROLLUP_AMOUNTS) | set(guard.PROTECTED)) - {
                "sales_currency_code",
                "ad_spend_currency_code",
                "refund_currency_code",
            }
            cx.execute(
                text(
                    (
                        "CREATE TEMP TABLE mart_daily_sales_item_day (\n"
                        "                id int primary key, source_account_ref text default "
                        "'a',store_id text default 's',\n"
                        "                item_id text default 'i',msku text default 'm',"
                        "local_sku text default 'k',\n"
                        "                business_date_la date default '2026-12-03',"
                        "platform_code text default '10008',\n"
                        "                sales_currency_code text default 'USD',"
                        "ad_spend_currency_code text default 'USD',\n"
                        "                refund_currency_code text default 'USD',"
                        "wfs_fee_currency_code text default 'USD',\n"
                        "                wfs_fee_expected_unit_amount numeric default 4.45,"
                        "wfs_fee_expected_total_amount numeric default 34.50,\n"
                        "                wfs_fee_unit_amount numeric default 4.45,"
                        "wfs_fee_source text default 'product_management',\n"
                        "                cost_status text default 'complete',"
                        "missing_cost_codes_json jsonb default '[]',"
                        "calculation_warnings_json jsonb default '[]',"
                        "                source_lineage_json jsonb default '{}',"
                        "gross_profit_amount numeric default 20,\n"
                        "                owner_name text default 'original',fx numeric "
                        "default 7.2,\n"
                        "                gross_margin numeric, roi numeric, updated_at "
                        "timestamptz,"
                    )
                    + ",".join(n + " numeric default 0" for n in sorted(nums))
                    + ")"
                )
            )
            cx.execute(
                text("""INSERT INTO mart_daily_sales_item_day
              (id,sales_qty,cost_quantity,sales_amount,wfs_fee_total_amount,wfs_low_price_surcharge_amount,
               purchase_cost_total_usd,first_leg_cost_total_usd,storage_fee_total_amount)
              values(1,10,10,89.90,44.50,10,9,1,6)""")
            )
            cx.execute(
                text(
                    "CREATE TEMP TABLE mart_order_profit_sku_day AS SELECT * FROM "
                    "mart_daily_sales_item_day"
                )
            )
            cx.execute(
                text("""CREATE TEMP TABLE ops_wfs_operating_rates (
               source_account_ref text,store_id text,item_id text,msku text,sale_day date,
               charged_base numeric,standard_base numeric,low_price_applicable boolean)""")
            )
            yield cx
    finally:
        engine.dispose()


def observe(db, day, charge, standard, flag=True):
    db.execute(
        text("INSERT INTO ops_wfs_operating_rates VALUES ('a','s','i','m',:d,:c,:s,:f)"),
        dict(d=day, c=charge, s=standard, f=flag),
    )


def selected(db):
    return db.scalar(
        text("select count(*) from mart_daily_sales_item_day k where " + WHERE + replay.DAY_FILTER),
        ARGS,
    )


def change(db):
    replay.replay_wfs(db, "a", DAY, WHERE, ARGS, period_rates(db, "a", DAY, True))


def facts(monkeypatch):
    pieces = {
        "o": dict(
            pn="o", customer="c", qty=10, debit="40.05", gross="89.90", bids=["1"], period="p"
        )
    }
    monkeypatch.setattr(replay, "read", lambda *a: {("a", *KEY, str(DAY)): pieces})
    monkeypatch.setattr(replay.lp, "load_day", lambda *a: {KEY: ([(D(10), D("8.99"))], 1, D(10))})


def test_first_drop_and_legacy_replay(db, monkeypatch):
    facts(monkeypatch)
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        db.execute(text("UPDATE " + table + " SET roi=2"))
    observe(db, DAY, "3.01", "3.45")
    assert selected(db) == 1
    change(db)
    db.execute(text("UPDATE mart_daily_sales_item_day SET updated_at=NULL"))
    change(db)
    d = db.execute(text("select * from mart_daily_sales_item_day")).mappings().one()
    assert d["updated_at"] is None and d["wfs_fee_expected_unit_amount"] == D("3.45")
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        r = db.execute(text("select * from " + table)).mappings().one()
        assert r["wfs_fee_total_amount"] == D("44.50") and r["gross_profit_amount"] == D("20")
        assert r["wfs_low_price_surcharge_amount"] == 10 and r["roi"] == D("2")
        assert r["owner_name"] == "original" and r["fx"] == D("7.2")
        assert (
            r["purchase_cost_total_usd"],
            r["first_leg_cost_total_usd"],
            r["storage_fee_total_amount"],
        ) == (9, 1, 6)


def test_refresh_rounding_before_and_after_old_anomaly(db, monkeypatch):
    facts(monkeypatch)
    observe(db, DAY, "4.95", "3.45")
    for expected in (False, True):
        prev, history = rebuild.snapshot(db, "a", DAY)
        assert bool(prev) == expected
        rates = history if prev else active_rates(db, "a", DAY, True)
        row = db.execute(text("select * from mart_daily_sales_item_day")).mappings().one()
        fresh = dict(
            row, wfs_fee_expected_unit_amount=None, wfs_fee_source=None, wfs_fee_total_amount=None
        )
        assert replay.refine_row(rates, fresh, 10) * 10 + 10 == D("59.50")
        if not expected:
            change(db)
        rebuild.verify(db, "a", DAY, prev, rates)
    assert period_rates(db, "a", date(2026, 12, 4), True)[KEY] == D("4.95")


def test_same_actual_new_standard_restores(db, monkeypatch):
    facts(monkeypatch)
    observe(db, "2026-12-01", "4.95", "3.45")
    change(db)
    assert db.scalar(text("select wfs_fee_total_amount from mart_daily_sales_item_day")) == D(
        "59.50"
    )
    observe(db, DAY, "4.95", "4.95")
    assert period_rates(db, "a", DAY, True)[KEY] is None and selected(db) == 1
    change(db)
    assert (
        db.scalar(text("select wfs_fee_source from mart_daily_sales_item_day"))
        == "product_management"
    )
    assert db.scalar(text("select wfs_fee_total_amount from mart_daily_sales_item_day")) == D(
        "59.50"
    )
    assert selected(db) == 0


def test_flag_only_change(db, monkeypatch):
    facts(monkeypatch)
    observe(db, "2026-12-01", "4.95", "3.45")
    change(db)
    observe(db, DAY, "4.95", "3.45", False)
    change(db)
    assert db.scalar(text("select wfs_fee_total_amount from mart_order_profit_sku_day")) == D(
        "59.5"
    )
    assert (
        db.scalar(text("select wfs_low_price_surcharge_amount from mart_daily_sales_item_day"))
        == 10
    )


def test_profit_mismatch_stops_before_update(db, monkeypatch):
    facts(monkeypatch)
    observe(db, DAY, "4.95", "3.45")
    db.execute(text("update mart_order_profit_sku_day set gross_profit_amount=999"))
    with pytest.raises(ValueError, match=guard.ERROR):
        change(db)
    assert db.scalar(text("select wfs_fee_total_amount from mart_daily_sales_item_day")) == D(
        "44.50"
    )


def test_zero_qty_does_not_invent_charges(db):
    observe(db, DAY, "4.95", "3.45")
    db.execute(text("update mart_daily_sales_item_day set cost_quantity=0"))
    assert selected(db) == 0
    change(db)


def vote(n="o", fee="5.00", settled="2026-12-04", extra="0"):
    return dict(
        _order=n,
        _account="a",
        _store="s",
        _origin=1,
        _settled=settled,
        _qty="1",
        _amount=str(D(fee) + D(extra)),
        _extra=extra,
        item="i",
        sku="m",
        standard="3.45",
        low_price_applicable=True,
        value=fee,
        sale_date=str(DAY),
        evidence="proof",
    )


def links(rows):
    return bill.read_links(
        None, "a", "s", [("i", "m", r["_order"], "P", D(1), None, D(r["_amount"])) for r in rows]
    )


@pytest.mark.parametrize("bad", [None, 0, "4.99", "-5.00"])
def test_unconfirmed_statement_does_not_block_peer(bad):
    rows = [vote(), vote("ok", "4.01", extra="1")]
    ledger = links(rows)
    ledger.debits["i", "m", "o"] = bad
    d = bill.decide(rows + [rows[1]], ledger, "a", "s")
    assert d["i", "m", "P"] == (D("4.01"), 1, [rows[1]])


def test_matching_debit_cutoff_is_shared(monkeypatch):
    seed = vote()
    peers = [vote(n, "6", "2026-12-10") for n in ("a", "b")]
    ledger = links([seed, *peers])
    monkeypatch.setattr(bill, "load_bill_inputs", lambda *a: (ledger, peers))
    cutoff = date(2026, 12, 5)
    seed["_as_of"] = cutoff
    preview, _ = bill.resolve(None, "a", "s", [seed], 1, as_of=cutoff)
    saved = bill.prepare_days(None, "a", "s", [seed])
    assert preview == saved.decisions and D(saved[0]["value"]) == 5
    assert bill.resolve(None, "a", "s", [seed], 1)[0]["i", "m", "P"][0] == 6
    with pytest.raises(ValueError, match="MIXED_CUTOFF"):
        bill.prepare_days(None, "a", "s", [seed, peers[0]])


@pytest.mark.parametrize("cost,flag", [("4.00", True), ("3.45", False)])
def test_preexisting_day_basis_conflict(db, cost, flag):
    observe(db, DAY, 5, cost, flag)
    decisions = bill.decide([vote()], links([vote()]), "a", "s")
    bill.check_existing(db, "a", "s", decisions)
    assert decisions["i", "m", "P"][0] is None


def test_last_bill_display_economics():
    c = WfsAnomalyCandidate("a", "s", "m", D(9), D(4), D(5), D(100), 90, D("888"), "catalog", "v")
    rows = [vote(), vote("low", "5", extra="1"), vote("less", "3")]
    decisions = bill.decide(rows, links(rows), "a", "s")
    decisions["i", "m", "old"] = (D(9), 1, [vote("old", "9", "2026-11-01")])
    x = bill.case_for_period(c, N(unit_fee=D("3.45")), decisions, "i", "m")
    assert (x.sample_orders, x.sample_units, x.mode_count) == (3, 3, 2)
    assert x.net_sample_difference == D("2.65")
    assert x.theoretical_overcharge == x.estimated_sample_overcharge == D("3.10")
    assert x.rule_version.endswith(":bill12") and c.estimated_sample_overcharge == 888


def test_ordinary_sql_matches_exact_ledger_once(db):
    for table, cols in {
        "fact_walmart_order_items": """source_account_ref text,store_id text,item_id text,msku text,
            platform_order_no text, reference_no text,quantity numeric,business_date_la date,
            is_identity_current boolean, source_order_id text""",
        "fact_walmart_wfs_fee_actual": (
            "source_account_ref text,store_id text,item_id text,msku text,\n"
            "            platform_order_no text,sales_num numeric,actual_fee_amount numeric,"
            "settlement_date date,\n"
            "            currency_code text,collection_id uuid,source_type text"
        ),
        "ods_lingxing_walmart_bill_lines": (
            "source_account_ref text, store_id text,report_key text,\n"
            "            customer_order_no text,purchase_order_no text,"
            "customer_order_line_no text,purchase_order_line_no text,\n"
            "            partner_gtin text,partner_item_id text,transaction_type text,"
            "transaction_description text,\n"
            "            amount_type text,ship_qty int, amount numeric,fulfillment_type text,"
            "currency_code text,\n"
            "            lx_line_id text,raw_request_ref_id text,delete_flag int,"
            "missing_since date"
        ),
        "fact_settlement_order_lines": (
            "source_account_ref text,store_id text,item_id text,msku text,\n"
            "            purchase_order_no text,platform_order_no text,period_key text,"
            "quantity numeric,order_line_no text,\n"
            "            gtin text,wfs_fulfillment_fee_usd numeric,is_current boolean,"
            "line_kind text,fulfillment_type text"
        ),
    }.items():
        db.execute(text("CREATE TEMP TABLE " + table + " (" + cols + ")"))
    db.execute(
        text("""INSERT INTO fact_walmart_order_items VALUES
          ('a','s','i','m','o','cu',2,'2026-12-03',true,'oid')""")
    )
    db.execute(
        text("""INSERT INTO fact_settlement_order_lines VALUES
          ('a','s','i','m','o','cu','P',1,'1','g',-5,true,'sale','wfs'),
          ('a','s','i','m','o','cu','P',1,'2','g',-5,true,'sale','wfs')""")
    )
    seed = dict(vote(), _qty="2", _amount="10")

    def run():
        data = db.execute(text(bill.VOTE_LINKS), dict(a="a", s="s", items=["i"]))
        return bill.decide([seed], bill.read_links(db, "a", "s", data), "a", "s")

    assert run()["i", "m", "P"][0] == 5
    db.execute(text("UPDATE fact_settlement_order_lines SET order_line_no='1'"))
    assert not run()
    db.execute(text("""DELETE FROM fact_settlement_order_lines"""))
    db.execute(
        text("""INSERT INTO fact_settlement_order_lines VALUES
          ('a','s','i','m','o','cu','P',2,'1','g',-9.99,true,'sale','wfs')""")
    )
    assert not run()


def test_projection_keeps_case_money_and_old_evidence(db):
    import ast
    from pathlib import Path

    source = Path(bill.__file__).with_name("service.py").read_text()
    (method,) = [
        n
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.FunctionDef) and n.name == "_case_select_sql"
    ]
    sql = ast.literal_eval(method.body[0].value)
    projection = sql.split("left join lateral (")[-1].split(
        "from ops_wfs_fee_detection_evidence e"
    )[0]
    import re

    columns = set(re.findall(r"\be\.([a-z_]+)", projection))
    stmt = text(
        (
            "select latest_evidence.* from (values (:v)) as "
            "ops_wfs_fee_anomaly_cases(calculation_version)\n"
            "              left join lateral ("
        )
        + projection
        + " FROM (SELECT "
        + ",".join("99 as " + n for n in sorted(columns))
        + ") e) latest_evidence on true"
    )
    for v, expected in [("original", 99), ("version:bill12", None)]:
        r = db.execute(stmt, dict(v=v)).mappings().one()
        assert r["detected_at"] == 99
        for k in (
            "actual_unit_fee",
            "standard_unit_fee",
            "sample_units",
            "sample_orders",
            "theoretical_overcharge",
            "net_sample_difference",
            "mode_count",
        ):
            assert r[k] == expected


def test_wfs_task_excludes_foreign_sales_and_preserves_sku_total(db, monkeypatch):
    from app.modules.base_data_linkage import queue, scoped

    facts(monkeypatch)
    observe(db, DAY, "4.95", "3.45")
    db.execute(
        text("""insert into mart_daily_sales_item_day
        (id,item_id,msku,platform_code,sales_qty,cost_quantity,sales_amount,wfs_fee_total_amount,
        wfs_low_price_surcharge_amount) values (2,'j','other','OTHER',10,10,89.90,44.50,10)""")
    )
    db.execute(
        text("""update mart_order_profit_sku_day set sales_qty=20,sales_amount=179.8,
        wfs_fee_total_amount=89,wfs_low_price_surcharge_amount=20,gross_profit_amount=40""")
    )
    scope = queue.ImpactScope(store_ids=("s",), item_ids=("i",), sku_aliases=("m",), date_from=DAY)
    scoped.replay(
        db,
        dict(
            source_account_ref="a",
            source_kind="wfs_rate",
            old_scope=None,
            new_scope=scope.payload(),
        ),
        DAY,
    )
    assert db.scalar(
        text("SELECT wfs_fee_total_amount FROM mart_daily_sales_item_day WHERE id=2")
    ) == D("44.5")
    assert db.scalar(text("SELECT gross_profit_amount FROM mart_order_profit_sku_day")) == D("25")
    assert (
        db.scalar(
            text(
                "SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() AND "
                "locktype='advisory' AND granted"
            )
        )
        > 0
    )


@pytest.mark.parametrize("recovery", ["3.11", "3.45"])
def test_high_only_period_lifecycle(db, monkeypatch, recovery):
    from datetime import timedelta

    facts(monkeypatch)
    observe(db, DAY - timedelta(days=31), "4.95", "3.45")
    assert period_rates(db, "a", DAY, True)[KEY] == D("4.95")
    change(db)
    change(db)
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        assert db.execute(
            text(
                "SELECT wfs_fee_total_amount,gross_profit_amount,wfs_low_price_surcharge_amount "
                "FROM " + table
            )
        ).one() == (D("59.50"), 5, 10)
    observe(db, DAY, recovery, "3.45")
    assert selected(db) == 1
    change(db)
    change(db)
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        assert db.execute(
            text(
                "SELECT wfs_fee_total_amount,gross_profit_amount,wfs_low_price_surcharge_amount "
                "FROM " + table
            )
        ).one() == (D("44.50"), 20, 10)
    assert period_rates(db, "a", DAY + timedelta(days=1), True)[KEY] is None
    observe(db, DAY + timedelta(days=2), "6", "3.45")
    assert period_rates(db, "a", DAY + timedelta(days=2), True)[KEY] == 6


@pytest.mark.parametrize("mixed", [False, True])
def test_missing_price_isolated_review_is_idempotent(db, monkeypatch, mixed):
    from dataclasses import replace
    from datetime import UTC, datetime
    from uuid import uuid4

    from sqlalchemy.schema import CreateTable

    from app.modules.warehouse_wfs import automation_service as service
    from app.modules.warehouse_wfs import operating_rates
    from app.modules.warehouse_wfs.anomaly_detection import WfsStandardFee
    from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
    from app.modules.warehouse_wfs.models import WfsFeeDetectionEvidence, WfsFeeReviewFloor

    db.exec_driver_sql(
        "CREATE TEMP TABLE dim_walmart_listings AS SELECT 'a'::text "
        "source_account_ref,'s'::text store_id,'i'::text item_id,'m'::text msku"
    )
    ddl = CreateTable(WfsFeeDetectionEvidence.__table__, include_foreign_key_constraints=[])
    db.exec_driver_sql(
        str(ddl.compile(dialect=db.dialect)).replace("CREATE TABLE", "CREATE TEMP TABLE")
    )
    ddl = CreateTable(WfsFeeReviewFloor.__table__, include_foreign_key_constraints=[])
    db.exec_driver_sql(
        str(ddl.compile(dialect=db.dialect)).replace("CREATE TABLE", "CREATE TEMP TABLE")
    )
    batch = N(
        id=uuid4(),
        collection_status="verified",
        wfs_scope_status="verified_wfs",
        finished_at=datetime.now(UTC),
    )
    rows = [
        SettlementFeeRow(
            "a", "s", "m", str(i), D(1), D(0), D("290.70"), DAY.isoformat(), str(i), "verified_wfs"
        )
        for i in range(24)
    ]
    repository = N(
        get_detection_collection=lambda **kw: batch,
        list_rows=lambda **kw: rows,
        isolated_skus=lambda c: (),
    )
    monkeypatch.setattr(service, "WfsSettlementRepository", lambda session: repository)
    standard = WfsStandardFee(
        "a",
        "s",
        "m",
        D("5.75"),
        "product_management_rule",
        "v1",
        low_price_surcharge_applicable=True,
    )
    monkeypatch.setattr(
        service, "read_product_management_wfs_fees", lambda *a, **kw: {("a", *KEY): standard}
    )
    monkeypatch.setattr(service, "read_walmart_lifetime_sales_batch", lambda *a, **kw: {})
    db.exec_driver_sql(
        "ALTER TABLE ops_wfs_operating_rates ADD evidence_id uuid, "
        "ADD UNIQUE(store_id,item_id,msku,sale_day)"
    )
    db.exec_driver_sql(
        "CREATE TEMP TABLE ops_wfs_fee_anomaly_cases(id uuid,source_account_ref text,"
        "store_id text,item_id text,msku text)"
    )
    standard = replace(standard, unit_fee=D("3.45"))
    settings = N(
        wfs_detect_min_sample_units=10,
        wfs_detect_max_stale_days=14,
        wfs_auto_detect_enabled=True,
        wfs_auto_case_create_enabled=True,
    )
    intents = []
    monkeypatch.setattr(operating_rates.queue, "record_intent", lambda *a, **kw: intents.append(kw))
    orders = {}
    monkeypatch.setattr(operating_rates, "matched_orders", lambda *a: orders)
    peer = dict(
        vote("old", "3.11"), sale_date="2026-12-01", _settled=str(DAY), evidence=str(uuid4())
    )
    observe(db, date(2026, 12, 1), "3.11", "3.45")

    def bill_inputs(db, account, store, seeds, origin):
        return links([peer, *seeds]), [peer]

    monkeypatch.setattr(bill, "load_bill_inputs", bill_inputs)

    def run(persist):
        return service.detect_store_from_persisted_evidence(
            db,
            settings=settings,
            source_account_ref="a",
            store_id="s",
            start_date=DAY,
            end_date=DAY,
            detection_executed_at=datetime(2026, 12, 3, tzinfo=UTC),
            persist_evidence=persist,
            execute_cases=False,
        )

    charge = D("4.46") if mixed else D("5.95")
    if mixed:
        rows[:] = rows[:1]
    else:
        rows[:] = [
            replace(
                r,
                platform_order_no=str(i + 1),
                source_line_ref=str(i + 1),
                wfs_shipment_fee_amount=D("5.95"),
            )
            for i, r in enumerate(rows[:10])
        ]
        for persist in (False, True, True):
            preview = run(persist)
            assert (
                preview.overcharge_candidates,
                preview.review_required,
                preview.would_create,
            ) == (1, 1, 0)
            assert db.scalar(text("SELECT count(*) FROM ops_wfs_fee_review_floors")) == int(persist)
            assert not db.scalar(text("SELECT count(*) FROM ops_wfs_fee_detection_evidence"))
            assert not intents
        rows.clear()
    for i in range(10):
        po = str(i + 1)
        rows.append(
            SettlementFeeRow(
                "a",
                "s",
                "m",
                po,
                D(1),
                D(0),
                charge,
                DAY.isoformat(),
                po,
                "verified_wfs",
                D("8.99"),
            )
        )
        orders["i", "m", po] = N(day=DAY, settlement_date=DAY, qty=D(1), actual_fee_amount=charge)
    for _ in range(2):
        preview = run(True)
        assert preview.would_create == 1
        assert preview.review_required == int(mixed)
    assert db.execute(
        text("SELECT sample_orders,minimum_usd FROM ops_wfs_fee_review_floors")
    ).one() == ((1, D("286.25")) if mixed else (10, D("15")))
    assert db.execute(
        text("SELECT sample_orders,theoretical_overcharge FROM ops_wfs_fee_detection_evidence")
    ).one() == (10, (charge - D("4.45")) * 10)
    assert len(intents) == 1 and intents[0]["new_scope"].date_from == DAY
    assert db.execute(
        text("SELECT charged_base FROM ops_wfs_operating_rates ORDER BY sale_day")
    ).scalars().all() == [D("3.11"), charge - 1]
    facts(monkeypatch)
    change(db)
    change(db)
    for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
        assert db.execute(
            text(
                "SELECT wfs_fee_total_amount,gross_profit_amount,"
                "wfs_low_price_surcharge_amount FROM " + table
            )
        ).one() == (charge * 10, D("64.50") - charge * 10, 10)


def test_review_floor_migration(db):
    from pathlib import Path
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = Path(__file__).resolve().parents[3] / "alembic/versions/20261230_0164_wfs_review.py"
    migration = run_path(str(path))
    db.exec_driver_sql("CREATE TEMP TABLE gov_wfs_settlement_collections(id uuid PRIMARY KEY)")
    with Operations.context(MigrationContext.configure(db)):
        migration["upgrade"]()
        assert db.scalar(text("SELECT count(*) FROM ops_wfs_fee_review_floors")) == 0
        migration["downgrade"]()
        assert db.scalar(text("SELECT to_regclass('ops_wfs_fee_review_floors')")) is None
