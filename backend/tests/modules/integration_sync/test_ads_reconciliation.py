"""Provider-free PostgreSQL, each test rolls back its own fixture transaction."""

# ruff: noqa: F401, F811
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.modules.integration_sync import data_pages_business_rules_v2 as rules
from app.modules.integration_sync.ad_delivery_history import remember
from app.modules.integration_sync.ad_store import check_history, directory, item_owners
from app.modules.integration_sync.data_pages_ad_spend_recovery import recover_standard_ad_spend
from app.modules.integration_sync.data_pages_business_rules_v4 import (
    DataPagesRealSyncRunner as Runner,
)
from tests.modules.integration_sync.test_ad_campaign_sync import data, page, sample
from tests.modules.integration_sync.test_ad_delivery import (
    DAY,
    KEY,
    SEARCH,
    TS,
    batch,
    publish,
    row,
)
from tests.modules.integration_sync.test_ad_store import (
    ITEM_DAY,
    InvalidReport,
    catch_up,
    db,
    db_factory,
    needs_day,
    repair,
    resolve_row,
    rollup,
    runtime,
    seller_page,
    shops,
)

cost = SimpleNamespace(
    purchase_cost_unit_cny=Decimal("20"),
    first_leg_cost_unit_cny=Decimal("5"),
    exchange_rate=Decimal("1"),
    wfs_fee_unit_usd=Decimal("5"),
    storage_fee_unit_usd=Decimal("0"),
    owner_ref=None,
    fx_date=DAY,
    fx_source="test",
)


def test_spend_profit_replay(shops):
    d = shops
    with patch.object(
        rules, "load_daily_sales_costs", return_value={rules.normalize_sku_key("L1"): cost}
    ):
        d.execute(
            text("""
 INSERT INTO dim_walmart_listings
 (id,source_account_ref,store_id,item_id,msku,synced_at,created_at,updated_at)
 VALUES(gen_random_uuid(),'primary','s','321','sku1',now(),now(),now());
 INSERT INTO fact_walmart_sales_item_daily
 (id,business_date_la,business_timezone,source_account_ref,store_id,item_id,msku,local_sku,
 allocation_status,synced_at,created_at,updated_at,sales_amount,sales_qty,order_count)
 VALUES(gen_random_uuid(),'2026-12-20','America/Los_Angeles','primary','s','321','sku1','L1',
 'direct',now(),now(),now(),100,1,1);
 UPDATE fact_walmart_ad_item_sp_daily SET ad_spend_amount=30,business_date_la='2026-12-20';
 UPDATE gov_walmart_ad_daily_coverage SET ad_spend_amount=30,business_date_la='2026-12-20';
 """)
        )
        day = DAY + timedelta(days=15)
        repair.bind(d, "888", "s")
        runner = Runner(
            session=d,
            client=None,
            source_account_ref="primary",
            business_date=day,
            page_size=200,
            campaign_type="SV",
            max_advertisers=10,
        )
        for ms in ("sku1", "sku2", "sku1"):
            from app.modules.integration_sync.data_pages_real_sync import _ad_identity_hash

            ad = dict(
                advertiserId="888",
                itemId="321",
                campaignId="123",
                adSpend="30",
                mpSellerName="My Shop",
                msku=ms,
            )
            d.execute(
                text("update fact_walmart_ad_item_sp_daily set source_line_hash=:h"),
                dict(h=_ad_identity_hash(ad)),
            )
            runner._resolve_ads([ad])
            assert rollup(d, day, apply=True)[2] == 30
            if ms == "sku2":
                with pytest.raises(ValueError, match="PENDING_ALLOCATION"):
                    recover_standard_ad_spend(d, "primary", day)
                assert (
                    d.scalar(text("SELECT gross_profit_amount FROM mart_order_profit_sku_day"))
                    == 25
                )
            assert runner._refresh_daily_sales_mart() == 1
            assert runner._refresh_order_profit_mart() == 1
            pending = ms == "sku2"
            for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
                amount, profit, margin, roi = d.execute(
                    text(
                        "SELECT ad_spend_amount,gross_profit_amount,gross_margin,roi FROM " + table
                    )
                ).one()
                if pending:
                    assert (amount, profit, margin, roi) == (0, None, None, None)
                else:
                    assert (amount, profit, margin, roi) == (30, 25, Decimal(".25"), 1)
            codes = d.scalar(text("SELECT missing_cost_codes_json FROM mart_daily_sales_item_day"))
            assert ("ad_allocation_pending" in codes) == pending
            assert d.scalar(text("SELECT ad_spend_amount FROM fact_walmart_ad_item_sp_daily")) == 30


def test_publication_evidence_and_replacement(shops):
    repair.bind(shops, "888", "s")
    shops.execute(
        text("""
       UPDATE fact_walmart_ad_item_sp_daily SET ad_spend_amount=9;
       UPDATE gov_walmart_ad_daily_coverage SET ad_spend_amount=9
    """)
    )
    with pytest.raises(InvalidReport, match="missing historical"):
        repair.repair_day(shops, "888", ITEM_DAY, "s")
    seller_page(shops, "B")
    with pytest.raises(InvalidReport, match="conflict"):
        rollup(shops, ITEM_DAY, apply=True)
    assert needs_day(shops, ITEM_DAY)
    seller_page(shops, "My Shop")
    check_history(shops, "888", ITEM_DAY, "s")
    assert rollup(shops, ITEM_DAY, apply=True)[2] == 9
    assert not needs_day(shops, ITEM_DAY)


@pytest.mark.parametrize(
    "key,archive",
    [
        (KEY, False),
        (KEY, True),
        (SEARCH, False),
        (SEARCH, True),
        ("walmartGroupSpList", False),
        ("walmartPlatformSpList", False),
        ("config", False),
    ],
)
def test_no_bypass(shops, key, archive):
    repair.bind(shops, "888", "s")
    shops.execute(
        text("""
        UPDATE gov_walmart_ad_daily_coverage SET business_date_la=:day,
        pages='[{"id":"page","store_conflict": true}]'
    """),
        dict(day=DAY),
    )
    with pytest.raises(InvalidReport, match="conflict"):
        if key == "config":
            data.publish(
                shops, "888", DAY, TS, *data.read_pages(lambda _: page(sample()), "888", DAY)
            )
        else:
            publish(
                shops,
                key,
                batch(row(searchedKeyword="x", platform="app"), key=key),
                archive=archive,
            )
    assert not shops.scalar(
        text("SELECT count(*) FROM gov_ads_delivery_coverage WHERE advertiser_id='888'")
    )


def test_same_owner_resolution(shops):
    ts = datetime.now(UTC)
    advertiser = dict(advertiserId="888", mpSellerName="B")
    item = dict(advertiserId="888", mpSellerName="My Shop", itemId="new", adSpend=0)
    assert item_owners(shops, "primary", [advertiser, item], *directory(shops, "primary"))[
        "888"
    ] == (None, "ambiguous")
    runtime._write_ad_day(
        shops,
        account="primary",
        day=ts.astimezone(runtime.LA).date(),
        pages=[
            ("walmart_advertiser_list", uuid4(), ts, [advertiser]),
            ("walmart_ad_item_sp_list", uuid4(), ts, [item]),
        ],
        selected={},
        complete=True,
        now=ts,
    )
    assert (
        shops.scalar(
            text(
                "select mapping_status from biz_walmart_ad_account_store_mapping "
                "where advertiser_id='888'"
            )
        )
        == "ambiguous"
    )


def test_legacy_identity_cannot_reassign(shops):
    repair.bind(shops, "888", "s")
    seller_page(shops, "B")
    assert resolve_row(shops, mpSellerName="B", adSpend="9") == (None, None)
    shops.execute(
        text("""
        UPDATE fact_walmart_ad_item_sp_daily SET ad_item_id='42',ad_spend_amount=9;
        INSERT INTO fact_walmart_ad_item_sp_daily
        (id,business_date_la,source_account_ref,advertiser_id,store_id,source_line_hash,
        ad_type,campaign_id,item_id,ad_spend_amount,ad_spend_currency_code,synced_at,
        created_at,updated_at,msku,ad_item_id)
        VALUES(gen_random_uuid(),'2026-11-26','primary','888','s',repeat('b',64),
          'sv','123','321',0,'USD',now(),now(),now(),'old','42')
    """)
    )
    runner = SimpleNamespace(session=shops, source_account_ref="primary", business_date=ITEM_DAY)
    assert Runner._resolve_historical_ad_identities(runner) == 0
    assert shops.execute(
        text("select store_id,msku from fact_walmart_ad_item_sp_daily where ad_spend_amount=9")
    ).one() == (None, None)


def test_date_scope_and_preflight(shops):
    rollup(shops, ITEM_DAY, apply=True)
    with pytest.raises(InvalidReport, match="outside"):
        repair.bind(shops, "888", "s", [DAY])
    assert shops.scalar(text("select store_id from biz_ads_campaign_config")) is None
    shops.execute(text("update gov_walmart_ad_daily_coverage set row_count=2"))
    with pytest.raises(InvalidReport, match="count"):
        repair.repair_day(shops, "888", ITEM_DAY, "s")


def test_archive_superset(shops):
    assert publish(shops, KEY, batch(row()))
    complete = batch(row(), row(keywordId=444))
    assert publish(shops, KEY, complete, archive=True)
    assert not publish(shops, KEY, complete, archive=True)
    assert complete.archive_result == "IDENTICAL"
    assert (
        shops.scalar(
            text("SELECT row_count FROM gov_ads_delivery_coverage WHERE status='published'")
        )
        == 2
    )
    conflict = batch(row(keywordBid="2"), row(keywordId=444))
    assert not publish(shops, KEY, conflict, archive=True)
    assert conflict.archive_result == "REVIEW_REQUIRED"


def test_watermark(shops):
    for hour, bid in [(0, "0.5"), (4, "0.5"), (2, "0.4")]:
        remember(
            shops,
            "sp_auto_item",
            {"888/1/2/3/4": (TS + timedelta(hours=hour), uuid4(), dict(bid=bid))},
        )
    assert shops.scalars(text("select snapshot->>'bid' from hist_ads_config_version")).all() == [
        "0.5"
    ]


def test_link_late_group_and_retain_fields(shops):
    key = "walmartGroupSpList"
    assert publish(shops, key, batch(row(adGroupName="group", adGroupStatus="enabled"), key=key))
    assert not shops.scalar(text("select count(*) from biz_ads_ad_group"))
    for i, extra in enumerate([{}, dict(startDate=None, biddingStrategy={}, dailyBudget=11)]):
        pages, rows = data.read_pages(
            lambda _, extra=extra: page(sample(cid=111) | extra), "888", DAY
        )
        data.publish(shops, "888", DAY, TS + timedelta(hours=i), pages, rows)
    assert shops.scalar(text("select count(*) from biz_ads_ad_group")) == 1
    assert shops.execute(
        text(
            "select daily_budget,bidding_strategy,start_date_la::text,"
            "config_quality from biz_ads_campaign_config"
        )
    ).one() == (11, "dynamic", "2026-02-01", "partial")
    with pytest.raises(InvalidReport, match="empty"):
        data.publish(shops, "888", DAY, TS, [page()], {})


def test_backlog_over_one_day(shops):
    repair.bind(shops, "888", "s")
    shops.execute(
        text("""
        INSERT INTO gov_ads_delivery_coverage
          (source_account_ref,advertiser_id,store_id,ad_type,business_date_la,dimension,
            observed_at,run_id,row_count,expected_rows,pages,expected_pages,status,published_at)
        SELECT 'primary','888',null,'SP',date '2026-01-01'+i,'config',now(),
            gen_random_uuid(),0,0,1,1,'published',now()
        FROM generate_series(0,96) i;
        INSERT INTO dwd_walmart_ad_source_observations
          (observation_key,source_account_ref,source_interface,business_date_la,source_blob_id,
            source_ordinal,first_observed_at,last_observed_at,payload_json)
        SELECT md5(i::text)||md5(i::text),'primary','walmart_ad_item_sv_list',
            date '2026-01-01'+i,gen_random_uuid(),0,now(),now(),
            '{"advertiserId":"888","mpSellerName":"B"}'::jsonb FROM generate_series(0,95) i
    """)
    )
    for i in range(97):
        catch_up(shops, i % 96)
    assert (
        shops.scalar(
            text(
                "select count(*) from gov_ads_delivery_coverage "
                "where status='published' and store_id='s'"
            )
        )
        == 1
    )
    assert (
        shops.scalar(
            text(
                "select count(*) from gov_ads_reconciliation "
                "where purpose='revision' and retry_at>now()"
            )
        )
        == 96
    )


def test_atomic_plan(shops, db_factory, monkeypatch, capsys):
    import sys

    shops.commit()
    monkeypatch.setattr(repair, "get_session_factory", lambda: db_factory)
    monkeypatch.setenv("WALMART_AD_BOOTSTRAP_AUTHORIZED", "true")
    args = ["repair", "--advertiser", "888", "--start", str(ITEM_DAY), "--end", str(ITEM_DAY)]
    monkeypatch.setattr(sys, "argv", args)
    repair.main()
    plan = capsys.readouterr().out.split("PLAN ")[1].splitlines()[0]
    args.extend(["--apply", "--bind-account", "--expected-store", "s", "--expected-plan", plan])
    shops.execute(text("UPDATE gov_walmart_ad_daily_coverage SET run_id=gen_random_uuid()"))
    shops.commit()
    with pytest.raises(SystemExit):
        repair.main()
    monkeypatch.setattr(sys, "argv", args[:7])
    repair.main()
    args[-1] = capsys.readouterr().out.rsplit("PLAN ", 1)[1].splitlines()[0]
    monkeypatch.setattr(sys, "argv", args)
    original = repair.repair_day

    def fail(*a, **kw):
        result = original(*a, **kw)
        if len(a) > 4 and a[4]:
            raise InvalidReport("after rollup")
        return result

    monkeypatch.setattr(repair, "repair_day", fail)
    with pytest.raises(InvalidReport, match="after rollup"):
        repair.main()
    assert shops.scalar(text("select store_id from biz_walmart_ad_account_store_mapping")) is None
    assert not shops.scalar(text("select count(*) from mart_ads_campaign_daily"))
    shops.commit()
    monkeypatch.setattr(repair, "repair_day", original)
    repair.main()
    assert shops.scalar(text("select store_id from biz_walmart_ad_account_store_mapping")) == "s"
    assert (
        shops.scalar(text("select count(*) from gov_ads_reconciliation where purpose='repair'"))
        == 1
    )
    shops.commit()
    with pytest.raises(SystemExit):
        repair.main()


def test_archive_publisher_lock(shops):
    from sqlalchemy.exc import OperationalError

    with shops.get_bind().engine.begin() as other:
        other.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('ads:delivery:keywords:888',0))")
        )
        with pytest.raises(OperationalError) as err, shops.begin_nested():
            publish(shops, KEY, batch(row()), archive=True)
        assert err.value.orig.sqlstate == "55P03"
    publish(shops, KEY, batch(row()), archive=True)
    publish(shops, KEY, batch(row()), archive=True)
    assert (
        shops.scalar(
            text(
                "SELECT count(*) FROM gov_ads_delivery_coverage WHERE dimension='keywords' "
                "AND status='published' AND advertiser_id='888' "
            )
        )
        == 1
    )


@pytest.mark.parametrize("first", [333, 111])
def test_older_archive_reports_incomplete_newer_snapshot(shops, first):
    assert publish(shops, KEY, batch(row(keywordId=first), ts=TS + timedelta(days=1)))
    older = batch(row(), row(keywordId=444))
    assert not publish(shops, KEY, older, archive=True)
    assert older.archive_result == "NEWER_INCOMPLETE"
    assert shops.execute(
        text("""
        SELECT c.row_count,f.target_id FROM gov_ads_delivery_coverage c
        JOIN fact_ads_delivery_daily f USING(run_id,advertiser_id,dimension)
        WHERE c.advertiser_id='888' AND c.dimension='keywords' AND c.status='published'
        AND c.business_date_la=:day
    """),
        dict(day=DAY),
    ).one() == (1, str(first))


def test_missing_publication_cannot_supply_historical_sku(shops):
    repair.bind(shops, "888", "s")
    shops.execute(
        text("""
        DELETE FROM gov_walmart_ad_daily_coverage;
        UPDATE fact_walmart_ad_item_sp_daily SET ad_item_id='42',ad_spend_amount=9;
        INSERT INTO fact_walmart_ad_item_sp_daily
        (id,business_date_la,source_account_ref,advertiser_id,store_id,source_line_hash,
        ad_type,campaign_id,item_id,ad_spend_amount,ad_spend_currency_code,synced_at,
        created_at,updated_at,msku,ad_item_id)
        VALUES(gen_random_uuid(),'2026-11-26','primary','888','s',repeat('b',64),
          'sv','123','321',0,'USD',now(),now(),now(),'old','42')
    """)
    )
    runner = SimpleNamespace(session=shops, source_account_ref="primary", business_date=ITEM_DAY)
    assert Runner._resolve_historical_ad_identities(runner) == 0
    assert shops.execute(
        text("select store_id,msku from fact_walmart_ad_item_sp_daily where ad_spend_amount=9")
    ).one() == (None, None)


def test_partial_campaign_preserves_end_date_until_complete_update(shops):
    for i, (extra, expected) in enumerate(
        [
            (dict(endDate="2027-01-30"), "2027-01-30"),
            (dict(startDate=None, biddingStrategy=None, endDate=None), "2027-01-30"),
            (dict(endDate=None), None),
        ]
    ):
        pages, rows = data.read_pages(lambda _, kw=extra: page(sample() | kw), "888", DAY)
        data.publish(shops, "888", DAY, TS + timedelta(hours=i), pages, rows)
        assert (
            shops.scalar(text("SELECT end_date_la::text FROM biz_ads_campaign_config")) == expected
        )
