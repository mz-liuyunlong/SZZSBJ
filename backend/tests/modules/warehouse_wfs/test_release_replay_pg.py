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

    for prices, expected, state in [
        ([8, 9], 2, "partial"),
        ([8], 2, "retained"),
        ([8, 9, 13], 2, "complete"),
        ([13, 9, 8], 2, "complete"),
        ([10, 11, 9], 1, "complete"),
    ]:
        evidence = ([(D(1), D(p)) for p in prices], 3, D(3))
        monkeypatch.setattr(lp, "load_day", lambda *a, e=evidence: {KEY: e})
        before = daily()
        fee, proof = lp.decide(before, evidence, True, before)
        assert fee == expected and proof["state"] == state
        change(db)
        after = daily()
        assert after["source_lineage_json"][lp.PROOF] == proof
        for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
            assert db.execute(
                text(f"""select wfs_low_price_surcharge_amount,wfs_fee_total_amount,
            gross_profit_amount from {table}""")
            ).one() == (fee, total + fee, D("31.35") - total - fee)
    monkeypatch.setattr(policy, "WFS_PERIOD_RELEASED", False)
    monkeypatch.setattr(guard, "period_rates", lambda *a: pytest.fail("paused rates read"))
    _, rates = guard.snapshot(db, "a", DAY)
    if base == "5.00":
        assert rates[KEY] == 5
    else:
        assert not rates
    assert lp.booked_extra(daily(), daily()) == 1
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
        missing = (["purchase_cost_missing"] if other else []) + ([lp.PENDING] if pending else [])
        status = "partial" if missing else "complete"
        summary = ["daily_sales_cost_incomplete"] if missing else []
        assert read(daily) == (status, missing, D("44.50"), 20)
        assert read(profit) == (status, summary, D("44.50"), 20)
        warnings = db.scalar(text(f"SELECT calculation_warnings_json FROM {daily}"))
        assert warnings == ["keep"] + ([lp.PENDING] if pending else [])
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
