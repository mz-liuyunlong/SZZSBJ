"""Listing grade publishing must fail closed without audited ads and costs."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.modules.listing_rule_config.grade_publication import (
    PROOF_KEY,
    PROOF_ORIGIN,
    ListingGradePublicationService,
    _all_stores_day_ad_spend_positive,
    _day_is_attested,
)


def _financial_day(**kwargs):
    row = {
        "source_lineage_json": {
            PROOF_KEY: {
                "origin": PROOF_ORIGIN,
                "financial_complete": True,
                "advertising_complete": True,
                "zero_sales_coverage_confirmed": True,
                "evidence_sha256": "a" * 64,
            }
        },
        "sales_currency_code": "USD",
        "gross_profit_currency_code": "USD",
        "ad_spend_currency_code": "USD",
        "ad_spend_amount": 0,
        "sem_ad_spend_amount": 0,
        "cost_status": "complete",
        "missing_cost_codes_json": [],
        "gross_profit_amount": 2,
    }
    row.update(kwargs)
    return SimpleNamespace(**row)


def test_all_stores_zero_ad_spend_blocks_rating_day_not_single_store_zero():
    from decimal import Decimal

    assert not _all_stores_day_ad_spend_positive(None)
    assert not _all_stores_day_ad_spend_positive(Decimal("0"))
    assert _all_stores_day_ad_spend_positive(Decimal("0.01"))
    # One store with zero may be legitimate when other stores spent money.
    # The publication guard checks the aggregate across ALL stores/day.


def test_evidence_must_prove_both_finance_and_ads():
    assert _day_is_attested(_financial_day())
    assert not _day_is_attested(_financial_day(source_lineage_json={}))
    assert not _day_is_attested(_financial_day(ad_spend_amount=None))
    assert not _day_is_attested(_financial_day(cost_status="missing"))
    assert not _day_is_attested(_financial_day(gross_profit_currency_code="CNY"))
    incomplete_proof = _financial_day().source_lineage_json
    incomplete_proof[PROOF_KEY]["advertising_complete"] = False
    assert not _day_is_attested(_financial_day(source_lineage_json=incomplete_proof))


def test_zero_ads_is_not_proof_of_zero_advertising():
    assert not _day_is_attested(
        _financial_day(
            source_lineage_json={
                PROOF_KEY: {
                    "origin": PROOF_ORIGIN,
                    "financial_complete": True,
                    "advertising_complete": False,
                    "zero_sales_coverage_confirmed": True,
                    "evidence_sha256": "a" * 64,
                }
            }
        )
    )


def test_publisher_disabled_by_default_cannot_write():
    session = MagicMock(spec=Session)
    with patch("app.modules.listing_rule_config.grade_publication.get_settings") as settings:
        settings.return_value.listing_evaluation_publish_enabled = False
        with pytest.raises(RuntimeError, match="LISTING_GRADE_PUBLICATION_NOT_ENABLED"):
            ListingGradePublicationService(session).publish_run(run_id=uuid4())
    session.assert_not_called()
    session.get.assert_not_called()


def test_publisher_writes_verified_grade_from_daily_sales_without_marker(monkeypatch):
    from datetime import date, timedelta
    from decimal import Decimal

    from app.modules.listing_rule_config import grade_publication as publication
    from app.modules.listing_rule_config.batch import ListingEvaluationBatchService
    from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

    cutoff = date(2026, 12, 6)
    run_id = uuid4()
    listing_id = uuid4()
    snapshot_id = uuid4()
    run = SimpleNamespace(status="succeeded", rule_version=2, cutoff_date_la=cutoff)
    rule = SimpleNamespace(config_json=ListingGradeRuleConfig().model_dump(mode="json"))
    snap = SimpleNamespace(
        listing_id=listing_id,
        source_account_ref="account",
        store_id="store",
        item_id="item",
        msku="sku",
        published=False,
        publication_status="candidate_only",
        cutoff_date_la=cutoff,
        rule_version=2,
        current_lifecycle="稳定期",
        grade_candidate="A",
        evidence_json=[],
    )
    listing = SimpleNamespace(
        id=listing_id,
        source_account_ref=snap.source_account_ref,
        store_id=snap.store_id,
        item_id=snap.item_id,
        msku="sku",
        lifecycle_status="稳定期",
        product_grade="B",
    )
    rows = [
        _financial_day(
            id=uuid4(),
            business_date_la=cutoff - timedelta(days=i),
            source_lineage_json={},
            sales_amount=Decimal("100"),
            gross_profit_amount=Decimal("20"),
            ad_spend_amount=Decimal("1"),
            sem_ad_spend_amount=Decimal("0"),
        )
        for i in range(14)
    ]
    session = MagicMock(spec=Session)
    session.get.side_effect = [run, rule]
    session.scalars.side_effect = [[snapshot_id], rows]
    session.scalar.side_effect = [snap, listing, None, None]
    monkeypatch.setattr(
        publication,
        "get_settings",
        lambda: SimpleNamespace(listing_evaluation_publish_enabled=True),
    )
    monkeypatch.setattr(
        publication,
        "_all_stores_day_ad_spend_totals",
        lambda *_: {row.business_date_la: Decimal("100") for row in rows},
    )
    followups = MagicMock()
    monkeypatch.setattr(
        ListingEvaluationBatchService, "create_followups_for_published_run", followups
    )
    result = ListingGradePublicationService(session).publish_run(run_id=run_id, automatic=True)
    assert result.published == 1
    assert listing.product_grade == "A"
    assert snap.published and snap.publication_status == "published"
    assert snap.evidence_json[0].startswith("GRADE_PUBLISHED_DAILY_SALES_SHA256:")
    assert all(row.source_lineage_json == {} for row in rows)
    followups.assert_called_once_with(run_id=run_id)
