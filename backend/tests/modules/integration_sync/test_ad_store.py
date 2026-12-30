"""PostgreSQL tests use rollback-only fixtures and synthetic archives, never provider calls."""

import gzip
import hashlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.modules.integration_sync import ad_store_repair as repair
from app.modules.integration_sync.ad_campaign_data import InvalidReport, rollup
from app.modules.integration_sync.ad_campaign_tasks import needs_day
from app.modules.integration_sync.ad_delivery_archive import restore
from app.modules.integration_sync.ad_store import directory, resolve
from app.modules.integration_sync.ad_store_revisions import catch_up
from app.modules.integration_sync.data_pages_real_sync import (
    DataPagesRealSyncError,
    DataPagesRealSyncRunner,
    _ad_identity_hash,
)
from app.modules.new_products import sku_ad_foundation_runtime as runtime

# ruff: noqa: F401, F811
from tests.modules.integration_sync.test_ad_delivery import (
    DAY,
    KEY,
    SEARCH,
    SPECS,
    TS,
    batch,
    body_for,
    db,
    db_factory,
    page,
    publish,
    row,
)

ITEM_DAY = DAY - timedelta(days=8)


@pytest.fixture
def shops(db):
    db.execute(
        text("""
      INSERT INTO dim_lingxing_stores
       (id,source_account_ref,store_id,platform_code_raw,store_name,synced_at,created_at,updated_at)
       VALUES(gen_random_uuid(),'primary','s','10008','My Shop',now(),now(),now()),
       (gen_random_uuid(),'primary','b','10008','B',now(),now(),now()),
       (gen_random_uuid(),'primary','x','123','My Shop',now(),now(),now()),
       (gen_random_uuid(),'secondary','y','10008','My Shop',now(),now(),now());
      UPDATE dim_walmart_advertisers SET store_id=null WHERE advertiser_id='888';
      UPDATE biz_walmart_ad_account_store_mapping SET store_id=null, mapping_status='ambiguous',
        source_seller_name='My Shop',confirmed_at=null WHERE advertiser_id='888';
      INSERT INTO dim_walmart_listings
       (id,source_account_ref,store_id,item_id,msku,synced_at,created_at,updated_at)
       VALUES(gen_random_uuid(),'primary','b','321','other',now(),now(),now());
    """)
    )
    return db


def test_evidence_and_manual_protection(shops):
    names, _ = directory(shops, "primary")
    assert resolve(names, [" MY  Shop "]) == ("s", "confirmed")
    assert resolve(names, ["My Shop", "b"])[1] == "ambiguous"
    assert resolve(names, ["My Shop"], ["b"])[1] == "ambiguous"
    assert resolve({"x": {"s", "b"}}, ["x"])[1] == "ambiguous"
    assert resolve(names, [])[1] == "unmapped"
    assert runtime.confirmed_store(
        store_names=names, item_stores={}, facts=[("my shop", "321", "b")]
    ) == ("s", "confirmed")
    repair.bind(shops, "888", "s")
    runtime._upsert(
        shops,
        runtime.m.WalmartAdAccountStoreMapping_table,
        dict(
            source_account_ref="primary",
            advertiser_id="888",
            store_id="b",
            mapping_status="confirmed",
            source_seller_name="B",
            confirmed_at=TS,
            source_observed_at=TS,
            evidence_json={},
        ),
        newer="source_observed_at",
    )
    assert repair.target(shops, "888")[0] == "s"


def resolve_row(db, **extra):
    ad = (
        dict(
            advertiserId="888", itemId="321", campaignId="123", adSpend="30", mpSellerName="My Shop"
        )
        | extra
    )
    db.execute(
        text("UPDATE fact_walmart_ad_item_sp_daily SET source_line_hash=:h"),
        dict(h=_ad_identity_hash(ad)),
    )
    runner = SimpleNamespace(
        session=db, source_account_ref="primary", business_date=ITEM_DAY, summary=SimpleNamespace()
    )
    DataPagesRealSyncRunner._resolve_ads(runner, [ad])
    return db.execute(text("SELECT store_id,msku FROM fact_walmart_ad_item_sp_daily")).one()


def test_no_cross_store_fallback(shops):
    assert resolve_row(shops) == ("s", None)
    shops.execute(
        text("""
        INSERT INTO dim_walmart_listings
        (id,source_account_ref,store_id,item_id,msku,synced_at,created_at,updated_at)
        VALUES(gen_random_uuid(),'primary','s','321','own',now(),now(),now())
    """)
    )
    assert resolve_row(shops) == ("s", "own")
    assert resolve_row(shops, msku="other") == ("s", None)
    with pytest.raises(DataPagesRealSyncError, match="POSITIVE_AD_SPEND"):
        resolve_row(shops, mpSellerName="unknown")


def test_day_and_repair(shops):
    rollup(shops, ITEM_DAY, apply=True)
    shops.commit()
    assert not needs_day(shops, ITEM_DAY)
    shops.execute(
        text("""
      UPDATE fact_walmart_ad_item_sp_daily SET store_id='b',msku='other'
    """)
    )
    preview = repair.repair_day(shops, "888", ITEM_DAY, "s")
    assert preview["cross"] == 1
    assert shops.scalar(text("select store_id from fact_walmart_ad_item_sp_daily")) == "b"
    assert repair.bind(shops, "888", "s") == 1
    assert repair.repair_day(shops, "888", ITEM_DAY, "s", True)["items"] == 1
    shops.commit()
    assert not needs_day(shops, ITEM_DAY)
    assert repair.repair_day(shops, "888", ITEM_DAY, "s", True)["items"] == 0
    assert shops.execute(text("select store_id,msku from fact_walmart_ad_item_sp_daily")).one() == (
        "s",
        None,
    )
    assert shops.scalar(text("select revision from mart_ads_campaign_daily")) == 1


def test_mapping_only_drift(shops):
    rollup(shops, ITEM_DAY, apply=True)
    shops.commit()
    shops.execute(
        text("""
        UPDATE biz_walmart_ad_account_store_mapping SET mapping_status='confirmed',
         store_id='s',confirmed_at=now();
        UPDATE biz_ads_campaign_config SET settings='{"item_day":"2026-12-30"}'
    """)
    )
    assert needs_day(shops, ITEM_DAY)
    rollup(shops, ITEM_DAY, apply=True)
    assert not needs_day(shops, ITEM_DAY)
    assert (
        shops.scalar(text("SELECT settings->>'item_day' FROM biz_ads_campaign_config"))
        == "2026-12-30"
    )


def test_paid_transfer_rejected(shops):
    shops.execute(text("UPDATE fact_walmart_ad_item_sp_daily SET store_id='b',ad_spend_amount=4"))
    with pytest.raises(InvalidReport, match="paid"):
        repair.repair_day(shops, "888", ITEM_DAY, "s")


@pytest.mark.parametrize("key", [KEY, SEARCH])
def test_immutable_slice_repair(shops, key):
    b = batch(row(adSpend="0.13", searchedKeyword="test"), key=key)
    assert publish(shops, key, b, archive=True)
    repair.bind(shops, "888", "s")
    catch_up(shops, 17)
    catch_up(shops, 1)
    data = shops.execute(
        text("""
        SELECT c.status,f.store_id,f.source_blob_id,f.observed_at,f.spend_amount
        FROM fact_ads_delivery_daily f JOIN gov_ads_delivery_coverage c USING(run_id)
        WHERE f.advertiser_id='888' AND f.source_account_ref='primary'
        ORDER BY c.status
    """)
    ).all()
    assert len(data) == 2
    assert data[0][:2] == ("published", "s") and data[1][:2] == ("superseded", None)
    assert data[0][2:] == data[1][2:]
    assert not publish(shops, key, b, archive=True)
    assert not shops.scalar(text("select count(*) from hist_ads_config_version"))


def test_legacy_archive(tmp_path, shops):
    folder = tmp_path / "keywords" / str(DAY)
    folder.mkdir(parents=True)
    marker = folder / "888.done.json"

    def archive(**extra):
        body = body_for(SPECS[KEY], "888", DAY, 1, 200)
        del body["operationSourceType"]
        record = dict(
            provider="lingxing",
            api=SPECS[KEY].api,
            report="keywords",
            business_date_la=str(DAY),
            advertiser_id="888",
            page=1,
            total=1,
            detail_count=1,
            received_at=TS.isoformat(),
            request=body | extra,
            response=page(row()),
        )
        raw = gzip.compress(json.dumps(record).encode())
        (folder / "888.jsonl.gz").write_bytes(raw)
        marker.write_text(
            json.dumps(
                dict(
                    status="complete",
                    kind="keywords",
                    date=str(DAY),
                    advertiser="888",
                    rows=1,
                    pages=1,
                    sha256=hashlib.sha256(raw).hexdigest(),
                )
            )
        )
        return restore(marker)

    assert publish(shops, *archive(), archive=True)
    for invalid in [
        dict(day=7),
        dict(advertiserIds=[999]),
        dict(campaignType=[]),
        dict(reportFieldFilter={}),
        dict(operationSourceType="other"),
    ]:
        with pytest.raises(InvalidReport):
            archive(**invalid)


def test_rejected_or_homonymous_never_auto_bound(shops):
    shops.execute(
        text("""
      UPDATE biz_walmart_ad_account_store_mapping SET mapping_status='rejected'
       WHERE advertiser_id='888'
    """)
    )
    with pytest.raises(InvalidReport):
        repair.bind(shops, "888", "s")
    with pytest.raises(DataPagesRealSyncError):
        resolve_row(shops)
    shops.execute(
        text("""
      UPDATE biz_walmart_ad_account_store_mapping SET mapping_status='ambiguous'
       WHERE advertiser_id='888';
      UPDATE dim_lingxing_stores SET store_name='MY  SHOP' WHERE store_id='b'
    """)
    )
    with pytest.raises(InvalidReport):
        repair.bind(shops, "888", "s")


def test_broken_account_does_not_starve_day(db_factory, monkeypatch):
    from app.modules.integration_sync import ad_campaign_tasks as tasks

    monkeypatch.setattr(tasks, "enabled", lambda db: True)
    with db_factory.begin() as db:
        db.execute(
            text("""
           INSERT INTO gov_walmart_ad_daily_coverage
           (source_account_ref,business_date_la,ad_type,advertiser_id,run_id,pages,row_count,
            ad_spend_amount,currency_code,fetched_at,published_at)
           VALUES ('primary','2026-11-27','sp','777',gen_random_uuid(),'[]',1,1,'USD',now(),now())
        """)
        )
    with pytest.raises(InvalidReport, match="incomplete advertiser"):
        tasks.project(db_factory, ITEM_DAY)
    with db_factory() as db:
        assert (
            db.scalar(
                text("""
           SELECT count(*) FROM mart_ads_campaign_daily m
           JOIN biz_ads_campaign_config c ON m.campaign_ref=c.id
           WHERE c.advertiser_id='888' AND m.business_date_la='2026-11-27'
        """)
            )
            == 1
        )


def test_preview_and_lock_retry(db_factory, monkeypatch):
    from app.modules.integration_sync.ad_campaign_data import DayBusy

    calls = []

    def run(db):
        calls.append(1)
        if len(calls) == 1:
            raise DayBusy
        return db.scalar(text("show transaction_read_only"))

    monkeypatch.setattr(repair.time, "sleep", lambda n: None)
    assert repair.transaction(db_factory, False, run) == "on"
    assert len(calls) == 2


def test_store_only_charges_do_not_acquire_another_sku(shops):
    shops.execute(
        text("""
        UPDATE fact_walmart_ad_item_sp_daily SET ad_spend_amount=15.04;
        UPDATE gov_walmart_ad_daily_coverage SET ad_spend_amount=15.04;
    """)
    )
    seller_page(shops, "My Shop")
    repair.bind(shops, "888", "s")
    result = repair.repair_day(shops, "888", ITEM_DAY, "s", True)
    assert str(result["pending_spend"]) == "15.0400"
    assert shops.execute(
        text("""
        SELECT store_id,msku FROM fact_walmart_ad_item_sp_daily
        WHERE advertiser_id='888'
    """)
    ).one() == ("s", None)
    assert (
        shops.scalar(text("select spend_amount from mart_ads_campaign_daily"))
        == result["pending_spend"]
    )


def contradictory_source(shops):
    shops.execute(
        text("""
      INSERT INTO dwd_walmart_ad_source_observations
      (observation_key,source_account_ref,source_interface,business_date_la,source_blob_id,
       source_ordinal,first_observed_at,last_observed_at,payload_json)
      VALUES(repeat('d',64),'primary','walmart_ad_item_sp_list','2026-11-27',
             gen_random_uuid(),1,now(),now(),'{"advertiserId":"888","mpSellerName":"B"}')
    """)
    )


def test_historical_contradiction_blocks_preview(shops):
    contradictory_source(shops)
    with pytest.raises(InvalidReport, match="historical seller conflict"):
        repair.repair_day(shops, "888", ITEM_DAY, "s")


def test_new_shop_without_listing_then_protected_confirmation(shops):
    from datetime import UTC, datetime
    from uuid import uuid4

    ts = datetime.now(UTC)

    def ingest(seller):
        item = dict(advertiserId="888", itemId="new", mpSellerName=seller, adSpend=0)
        pages = [
            ("walmart_advertiser_list", uuid4(), ts, [{"advertiserId": "888"}]),
            ("walmart_ad_item_sp_list", uuid4(), ts, [item]),
        ]
        runtime._write_ad_day(
            shops,
            account="primary",
            day=ts.astimezone(runtime.LA).date(),
            pages=pages,
            selected={},
            complete=True,
            now=ts,
        )

    ingest("My Shop")
    assert repair.target(shops, "888")[1].mapping_status == "confirmed"
    ingest("B")
    assert repair.target(shops, "888")[0] == "s"


def test_conflict_blocks_old_campaign_after_commit(shops):
    repair.bind(shops, "888", "s")
    shops.execute(
        text("""
    UPDATE fact_walmart_ad_item_sp_daily SET ad_spend_amount=9;
    UPDATE gov_walmart_ad_daily_coverage SET ad_spend_amount=9,pages='[{"id":"raw"}]'
    """)
    )
    assert resolve_row(shops, mpSellerName="B", adSpend="9") == (None, None)
    shops.commit()
    with pytest.raises(InvalidReport):
        rollup(shops, ITEM_DAY, apply=True)
    shops.rollback()
    assert not shops.scalar(text("select count(*) from mart_ads_campaign_daily"))
    with pytest.raises(InvalidReport):
        repair.repair_day(shops, "888", ITEM_DAY, "s")
    seller_page(shops, "My Shop")
    assert resolve_row(shops, adSpend="9") == ("s", None)
    assert rollup(shops, ITEM_DAY, apply=True)[2] == 9


def test_scoped_receipt_and_existing_pending_spend(shops):
    from app.modules.integration_sync import listing_daily_coverage as lc
    from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncSummary

    ad = dict(
        advertiserId="888", itemId="321", campaignId="123", adSpend="30", mpSellerName="My Shop"
    )
    shops.execute(
        text("update fact_walmart_ad_item_sp_daily set source_line_hash=:h,ad_spend_amount=30"),
        dict(h=_ad_identity_hash(ad)),
    )
    shops.execute(text("update gov_walmart_ad_daily_coverage set ad_spend_amount=30"))
    runner = SimpleNamespace(
        session=shops,
        source_account_ref="primary",
        business_date=ITEM_DAY,
        summary=DataPagesRealSyncSummary("primary", ITEM_DAY),
        advertiser_ids=["888", "999"],
        store_ids=[],
        max_advertisers=10,
        campaign_type="SV",
    )
    DataPagesRealSyncRunner._resolve_ads(runner, [ad])
    receipt = lc.completed_receipt(lc.AD_LANES[2], runner)
    proof = dict(business_date=str(ITEM_DAY), phase="committed", store_ids=["s", "b"])
    rows = [(i, lc.COVERAGE_EVENT, proof) for i in (lc.SALES, lc.REFUNDS)] + [
        (lc.AD_LANES[2], lc.COVERAGE_EVENT, receipt)
    ]

    def covered(store):
        return ITEM_DAY in lc.coverage_days(rows, store=store, start=ITEM_DAY, cutoff=ITEM_DAY)[1]

    assert covered("b") and not covered("s")
    assert not covered("unknown")
    repair.bind(shops, "888", "s")
    for apply in (False, True, True):
        result = repair.repair_day(shops, "888", ITEM_DAY, "s", apply)
        assert result["items"] == 0 and result["pending_spend"] == 30
    assert shops.scalar(text("SELECT spend_amount FROM mart_ads_campaign_daily")) == 30
    runner.summary.ad_unresolved_rows += 1
    assert lc.completed_receipt(lc.ADS, runner)["phase"] == "incomplete"


def test_config_relinked_only_for_matching_publication(shops):
    from datetime import UTC, datetime

    from tests.modules.integration_sync.test_ad_campaign_sync import (
        data,
        sample,
    )
    from tests.modules.integration_sync.test_ad_campaign_sync import page as campaign_page

    pages, rows = data.read_pages(lambda _: campaign_page(sample()), "888", DAY)
    data.publish(shops, "888", DAY, datetime.now(UTC), pages, rows)
    shops.execute(
        text(
            "update biz_walmart_ad_account_store_mapping set store_id='s',"
            "mapping_status='confirmed',confirmed_at=now()"
        )
    )
    catch_up(shops, 1)
    catch_up(shops, 2)
    assert shops.execute(
        text("""
      select b.store_id,c.store_id,b.last_complete_run_id=c.run_id,b.daily_budget
      from biz_ads_campaign_config b cross join gov_ads_delivery_coverage c
      where c.status='published'
    """)
    ).one() == ("s", "s", True, 10.5)
    assert (
        shops.scalar(
            text(
                "select count(*) from gov_ads_delivery_coverage "
                "where advertiser_id='888' and dimension='config'"
            )
        )
        == 2
    )


@pytest.mark.parametrize("apply", [True, False])
def test_unchanged_history_still_checked(shops, apply):
    shops.execute(text("UPDATE fact_walmart_ad_item_sp_daily SET store_id='s'"))
    if apply:
        repair.bind(shops, "888", "s")
    with pytest.raises(InvalidReport, match="historical seller conflict"):
        contradictory_source(shops)
        repair.repair_day(shops, "888", ITEM_DAY, "s", apply)


def test_conflict_with_malformed_reference_cannot_commit(shops):
    repair.bind(shops, "888", "s")
    with pytest.raises(DataPagesRealSyncError, match="CONFLICT_MISSING_PAGE"):
        resolve_row(shops, mpSellerName="B", adSpend="9")


def test_old_config_revision_preserves_newer_run_and_bid(shops):
    from datetime import UTC, datetime

    from tests.modules.integration_sync.test_ad_campaign_sync import data, sample
    from tests.modules.integration_sync.test_ad_campaign_sync import page as campaign_page

    for day, budget in ((DAY, 10), (DAY + timedelta(days=1), 23)):
        pages, rows = data.read_pages(
            lambda _, budget=budget: campaign_page(sample() | dict(dailyBudget=budget)), "888", day
        )
        data.publish(shops, "888", day, datetime.now(UTC), pages, rows)
    shops.execute(
        text(
            "update biz_walmart_ad_account_store_mapping set store_id='s',"
            "mapping_status='confirmed',confirmed_at=now()"
        )
    )
    current = shops.scalar(text("select last_complete_run_id from biz_ads_campaign_config"))
    catch_up(shops, 1)
    assert shops.execute(
        text("select last_complete_run_id,daily_budget from biz_ads_campaign_config")
    ).one() == (current, 23)
    catch_up(shops, 0)
    assert shops.execute(
        text("""
        select b.store_id,b.daily_budget,c.business_date_la from biz_ads_campaign_config b
        join gov_ads_delivery_coverage c on c.run_id=b.last_complete_run_id
        where c.status='published'
    """)
    ).one() == ("s", 23, DAY + timedelta(days=1))


def seller_page(db, seller):
    db.execute(
        text("UPDATE fact_walmart_ad_item_sp_daily SET source_line_hash=:digest"),
        dict(digest=_ad_identity_hash(dict(itemId="321", campaignId="123"))),
    )
    db.execute(
        text("""
        WITH origin AS (
          INSERT INTO dwd_walmart_ad_source_observations
            (observation_key,source_account_ref,source_interface,business_date_la,
             source_blob_id,source_ordinal,first_observed_at,last_observed_at,payload_json)
          VALUES(md5(CAST(:seller AS text))||md5(CAST(:seller AS text)),
            'primary','walmart_ad_item_sv_list','2026-11-27',
            gen_random_uuid(),1,now(),now(),jsonb_build_object('advertiserId','888',
             'mpSellerName',CAST(:seller AS text),'itemId','321','campaignId','123',
             'campaignType','video','adSpend',(SELECT ad_spend_amount::text
              FROM fact_walmart_ad_item_sp_daily WHERE advertiser_id='888' AND ad_type='sv'
                AND business_date_la='2026-11-27'))) RETURNING source_blob_id
        )
        UPDATE gov_walmart_ad_daily_coverage
        SET pages=jsonb_build_array(jsonb_build_object('id',origin.source_blob_id))
        FROM origin WHERE advertiser_id='888'
    """),
        dict(seller=seller),
    )
