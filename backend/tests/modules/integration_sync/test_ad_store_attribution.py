"""Synthetic published ads only. No provider calls or persistent writes."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.modules.data_pages.models import (
    LingxingStoreDimension,
    WalmartAdDailyCoverage,
    WalmartAdItemSpDailyFact,
)
from app.modules.integration_sync.ad_store_attribution import StoreSpend
from app.modules.integration_sync.data_pages_real_sync import _ad_identity_hash
from app.modules.new_products.sku_ad_foundation_models import (
    WalmartAdAccountStoreMapping,
    WalmartAdSourceObservation,
)
from app.modules.settlement_profit.store_month.compute import compute
from app.modules.settlement_profit.store_month.sources import read_ads
from tests.modules.integration_sync.test_ad_daily_postgresql import _isolated_engine
from tests.modules.settlement_profit.test_store_month_compute import (
    P1,
    P2,
    STORE,
    bill,
    inputs,
    line,
    sale,
)

DAY = P1.start
NOW = datetime.now(UTC)
RAW = {
    "advertiserId": "a1",
    "campaignType": "video",
    "campaignId": "c1",
    "adGroupId": "g1",
    "itemId": "1001",
    "key": "1001",
    "mpSellerName": "Seller",
    "adSpend": "7.63",
    "currencyCode": "USD",
}


@pytest.fixture
def db():
    engine = _isolated_engine()
    with Session(engine) as session:
        yield session
        session.rollback()
    engine.dispose()


def shop(store, name, account="primary"):
    return LingxingStoreDimension(
        source_account_ref=account,
        platform_code_raw="10008",
        platform_code="walmart",
        store_id=store,
        store_name=name,
        synced_at=NOW,
    )


def report(kind, spend, blob=None):
    return WalmartAdDailyCoverage(
        source_account_ref="primary",
        advertiser_id="a1",
        ad_type=kind,
        business_date_la=DAY,
        run_id=uuid4(),
        pages=[{"id": str(blob)}] if blob else [],
        row_count=1,
        ad_spend_amount=D(spend),
        currency_code="USD",
        fetched_at=NOW,
        published_at=NOW,
    )


def fact(kind, store, item, amount, digest):
    return WalmartAdItemSpDailyFact(
        source_account_ref="primary",
        advertiser_id="a1",
        ad_type=kind,
        store_id=store,
        item_id=item,
        source_key=item,
        business_date_la=DAY,
        ad_spend_amount=D(amount),
        ad_spend_currency_code="USD",
        source_line_hash=digest,
        synced_at=NOW,
    )


def observation(blob, raw, ordinal=0):
    return WalmartAdSourceObservation(
        observation_key=uuid4().hex + uuid4().hex,
        source_account_ref="primary",
        source_interface="walmart_ad_item_sv_list",
        business_date_la=DAY,
        source_blob_id=blob,
        source_ordinal=ordinal,
        payload_json=raw,
        first_observed_at=NOW,
        last_observed_at=NOW,
    )


def seed(db):
    blob = uuid4()
    sp, sv = report("sp", "5"), report("sv", "7.63", blob)
    target = fact("sv", None, "1001", "7.63", _ad_identity_hash(RAW))
    obs = observation(blob, RAW)
    db.add_all(
        [
            shop(STORE, "Seller"),
            shop("other", "Other"),
            shop("foreign", "Seller", "secondary"),
            sp,
            sv,
            fact("sp", STORE, "real", "5", "a" * 64),
            target,
            obs,
        ]
    )
    return sp, sv, target, obs


def read(db, store=STORE):
    db.flush()
    return read_ads(db, store_id=store, start=DAY, end=DAY)


def test_requested_days_verify_every_selected_page_only_in_its_scope(db):
    _, sv, _, obs = seed(db)
    other_blob = uuid4()
    sv.pages = [{"id": str(obs.source_blob_id)}, {"id": str(other_blob)}]
    extra = observation(other_blob, RAW, 1)
    wrong = RAW | {"mpSellerName": "Other"}
    next_day = observation(other_blob, wrong, 2)
    next_day.business_date_la = DAY + timedelta(days=1)
    other_source = observation(other_blob, wrong, 3)
    other_source.source_account_ref = "secondary"
    other_parser = observation(other_blob, wrong, 4)
    other_parser.source_interface = "walmart_ad_item_sp_list"
    db.add_all([extra, next_day, other_source, other_parser, observation(uuid4(), wrong)])
    result = read(db)
    assert not result.issues
    assert set(result.store_only[0].evidence) == {(obs.source_blob_id, 0), (other_blob, 1)}
    db.add(observation(other_blob, wrong, 5))
    assert read(db).issues[DAY] == 1


def test_sp_confirms_sv_once_and_only_current_pages_count(db):
    _, sv, target, obs = seed(db)
    db.add(
        WalmartAdAccountStoreMapping(
            source_account_ref="primary", advertiser_id="a1", mapping_status="ambiguous"
        )
    )
    db.add(observation(obs.source_blob_id, RAW, 1))
    db.add(observation(uuid4(), RAW | {"mpSellerName": "Other"}))
    result = read(db)
    assert result.spend == [(DAY, "real", "sp", D(5))]
    assert not result.issues and (DAY, "sv") in result.covered
    (entry,) = result.store_only
    assert entry.amount == D("7.63") and entry.store_id == STORE and len(entry.evidence) == 2
    assert entry.source_line_hash == target.source_line_hash
    assert target.store_id is None and target.item_id == "1001"
    other = read(db, "other")
    assert not other.store_only and not other.spend and not other.issues
    replacement = uuid4()
    sv.pages = [{"id": str(replacement)}]
    sv.run_id = uuid4()
    assert read(db).issues[DAY] == 1
    db.add(observation(replacement, RAW))
    assert read(db).store_only[0].evidence == ((replacement, 0),)
    # A subsequent real product mapping replaces the store-only classification.
    target.store_id = STORE
    target.item_id = "real"
    target.msku = "sku"
    result = read(db)
    assert not result.store_only and sum(x[3] for x in result.spend) == D("12.63")


@pytest.mark.parametrize(
    "case",
    [
        "multiple",
        "duplicate_name",
        "seller",
        "no_witness",
        "unpublished",
        "wrong_channel",
        "wrong_hash",
        "wrong_day",
        "wrong_account",
        "duplicate_conflict",
        "rejected",
        "confirmed_other",
        "zero_witness",
        "bad_amount",
        "amount_mismatch",
        "missing_amount",
        "wrong_currency",
        "invalid_page",
        "direct_conflict",
    ],
)
def test_conflicts_are_pending_not_guesses(db, case):
    sp, sv, _, obs = seed(db)
    if case == "multiple":
        db.add(fact("sp", "other", "real2", "1", "b" * 64))
        sp.row_count = 2
        sp.ad_spend_amount = D(6)
    elif case == "duplicate_name":
        db.add(shop("another", "Seller"))
    elif case == "confirmed_other":
        db.add(
            WalmartAdAccountStoreMapping(
                source_account_ref="primary",
                advertiser_id="a1",
                store_id="other",
                mapping_status="confirmed",
                confirmed_at=NOW,
                evidence_json={"source": "test"},
            )
        )
    elif case == "zero_witness":
        sp.ad_spend_amount = D(0)
        next(
            row
            for row in db.new
            if isinstance(row, WalmartAdItemSpDailyFact) and row.ad_type == "sp"
        ).ad_spend_amount = D(0)
    elif case == "no_witness":
        db.expunge(sp)
    elif case == "unpublished":
        sv.published_at = None
    elif case == "wrong_day":
        obs.business_date_la = P2.start
    elif case == "wrong_account":
        obs.source_account_ref = "different"
    elif case == "duplicate_conflict":
        db.add(observation(obs.source_blob_id, RAW | {"mpSellerName": "Other"}, 1))
    elif case == "rejected":
        db.add(
            WalmartAdAccountStoreMapping(
                source_account_ref="primary", advertiser_id="a1", mapping_status="rejected"
            )
        )
    elif case == "invalid_page":
        sv.pages = [{"id": "broken"}]
    else:
        changes = {
            "wrong_channel": {"campaignType": "sba"},
            "wrong_hash": {"campaignId": "c2"},
            "seller": {"mpSellerName": "seller"},
            "bad_amount": {"adSpend": "broken"},
            "amount_mismatch": {"adSpend": "9"},
            "missing_amount": {"adSpend": None},
            "wrong_currency": {"currencyCode": "CNY"},
            "direct_conflict": {"storeId": "other"},
        }
        obs.payload_json = RAW | changes[case]
    result = read(db)
    assert not result.store_only and result.issues[DAY] >= 1
    assert (DAY, "sv") not in result.covered
    assert not read(db, "other").store_only


def test_direct_store_no_fake_product_and_zero_does_not_block(db):
    _, sv, target, _ = seed(db)
    target.store_id = STORE
    db.add(fact("sv", None, "unknown", "0", "b" * 64))
    sv.row_count = 2
    result = read(db)
    assert not result.issues and result.store_only[0].method == "direct"
    assert all(r[1] != "1001" for r in result.spend)
    assert not read(db, "other").store_only


def test_diagnostic_does_not_change_profit_or_create_a_product():
    entry = StoreSpend(DAY, "sv", D("7.63"), "a" * 64, "seller_positive", "a1", STORE, uuid4())
    rows = sale("A", "20", "0") + [bill("Walmart Product Advertising", "-4", ttype="Service Fee")]
    base = inputs(
        periods=[replace(P1, walmart_payable=D("16"), line_count=len(rows))],
        bill_rows={P1.key: rows},
        order_lines=[line("2", "20", "0")],
    )
    before = compute(base)
    after = compute(replace(base, ad_store_only=[entry]))
    assert before.items == after.items
    values = after.reconcile[0].values
    assert values["detail"]["store_profit"] == before.reconcile[0].values["detail"]["store_profit"]
    assert D(values["detail"]["store_profit"]["profit_usd"]) == D("13")
    assert values["detail"]["ad_store_only_usd"] == {"sv": "7.63"}
    assert values["ad_vs_bill_usd"] == before.reconcile[0].values["ad_vs_bill_usd"] + entry.amount
    assert values["detail"]["ad_spend_by_type"]["sv"] == "7.63"
    assert values["diff_usd"] == before.reconcile[0].values["diff_usd"]
    with pytest.raises(ValueError, match="scope mismatch"):
        compute(replace(base, ad_store_only=[replace(entry, store_id="other")]))
    overlap = compute(replace(base, periods=[P1, replace(P2, start=DAY)], ad_store_only=[entry]))
    for rec in overlap.reconcile:
        assert "ad_store_only_usd" not in rec.values["detail"]
        assert "sv" not in rec.values["detail"]["ad_spend_by_type"]
