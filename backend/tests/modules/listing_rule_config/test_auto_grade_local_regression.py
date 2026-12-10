"""Regression coverage for the local Listing auto-publication patch."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.modules.listing_rule_config import tasks
from app.modules.listing_rule_config.grade_publication import (
    PROOF_KEY,
    PROOF_ORIGIN,
    _mark_automatic_block,
    verified_financial_result,
)
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CUTOFF = date(2026, 12, 6)


def _rows(attested):
    rows = []
    for i in range(14):
        row = SimpleNamespace(
            business_date_la=CUTOFF - timedelta(days=i),
            sales_amount=Decimal("100"),
            gross_profit_amount=Decimal("20"),
            cost_status="complete",
            missing_cost_codes_json=[],
            sales_currency_code="USD",
            gross_profit_currency_code="USD",
            ad_spend_currency_code="USD",
            ad_spend_amount=Decimal("1"),
            sem_ad_spend_amount=Decimal("0"),
            source_lineage_json={},
        )
        if attested:
            row.source_lineage_json[PROOF_KEY] = {
                "origin": PROOF_ORIGIN,
                "financial_complete": True,
                "advertising_complete": True,
                "zero_sales_coverage_confirmed": True,
                "evidence_sha256": "a" * 64,
            }
        rows.append(row)
    return rows


def test_verified_financial_grade_does_not_require_extra_proof():
    rows = _rows(True)
    totals = {row.business_date_la: Decimal("100") for row in rows}
    kwargs = dict(
        cutoff=CUTOFF, stage="稳定期", config=ListingGradeRuleConfig(), all_stores_ad_totals=totals
    )
    result = verified_financial_result(rows, **kwargs)
    assert result.grade == "A"
    assert result.valid_short == 7 and result.valid_medium == 14
    result = verified_financial_result(_rows(False), **kwargs)
    assert result.grade == "A" and result.valid_medium == 14
    assert verified_financial_result(rows + [rows[0]], **kwargs) is None
    kwargs["all_stores_ad_totals"] = {}
    assert verified_financial_result(rows, **kwargs).grade == "待评级"


def test_automatic_block_never_overwrites_grade_and_is_terminal_for_today():
    snap = SimpleNamespace(publication_status="candidate_only", evidence_json=[], published=False)
    _mark_automatic_block(snap, "PROOF_MISSING", automatic=True)
    assert snap.publication_status == "auto_blocked"
    assert snap.evidence_json == ["PROOF_MISSING"]
    assert not snap.published
    _mark_automatic_block(snap, "PROOF_MISSING", automatic=True)
    assert snap.evidence_json == ["PROOF_MISSING"]


def test_lifecycle_gate_requires_same_completed_cutoff_and_rule():
    session = MagicMock()
    result = session.execute.return_value.mappings.return_value.first
    for state, cutoff, version, expected in (
        ("running", CUTOFF, 2, False),
        ("failed", CUTOFF, 2, False),
        ("succeeded", CUTOFF - timedelta(days=1), 2, False),
        ("succeeded", CUTOFF, 1, False),
        ("succeeded", CUTOFF, 2, True),
    ):
        result.return_value = {"status": state, "cutoff_date_la": cutoff, "rule_version": version}
        assert (
            tasks._lifecycle_ready(session, today=date(2026, 12, 8), cutoff=CUTOFF, version=2)
            is expected
        )
    result.return_value = None
    assert not tasks._lifecycle_ready(session, today=date(2026, 12, 8), cutoff=CUTOFF, version=2)


def test_automatic_work_can_recover_followup_without_repeating_blocked_candidates():
    session = MagicMock()
    session.scalar.side_effect = [None, None]
    from uuid import uuid4

    assert not tasks._has_automatic_publication_work(session, uuid4())
    session.scalar.side_effect = [None, uuid4()]
    assert tasks._has_automatic_publication_work(session, uuid4())


def test_scheduler_waits_for_lifecycle_then_uses_independent_session(monkeypatch):
    from uuid import uuid4

    from app.modules.listing_rule_config import grade_publication

    settings = SimpleNamespace(
        listing_evaluation_scheduler_enabled=True,
        listing_evaluation_publish_enabled=True,
        listing_lifecycle_auto_enabled=True,
        listing_lifecycle_production_approved=True,
        app_env="production",
    )
    engine = MagicMock()
    lock = engine.connect.return_value.__enter__.return_value
    lock.scalar.return_value = True
    session_factory = MagicMock()
    session = session_factory.return_value.__enter__.return_value
    rule = SimpleNamespace(version=2)
    run_id = uuid4()
    run = SimpleNamespace(
        started_at=tasks.datetime.now(tasks.UTC),
        id=run_id,
        status="succeeded",
        cutoff_date_la=CUTOFF,
        rule_version=2,
    )
    gate = MagicMock(return_value=False)
    publisher = MagicMock()
    diagnostic = MagicMock()
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(tasks, "get_engine", lambda: engine)
    monkeypatch.setattr(tasks, "Session", session_factory)
    monkeypatch.setattr(tasks, "rule_is_due", lambda *_: True)
    monkeypatch.setattr(tasks, "rating_cutoff_la", lambda *_: CUTOFF)
    monkeypatch.setattr(tasks, "_lifecycle_ready", gate)
    monkeypatch.setattr(tasks, "_has_automatic_publication_work", lambda *_: True)
    monkeypatch.setattr(tasks, "ListingEvaluationBatchService", diagnostic)
    monkeypatch.setattr(grade_publication, "ListingGradePublicationService", publisher)
    session.scalar.return_value = rule
    tasks.scheduler_tick()
    diagnostic.assert_not_called()
    publisher.assert_not_called()
    gate.return_value = True
    session.scalar.side_effect = [rule, run]
    session.get.return_value = run
    tasks.scheduler_tick()
    session_factory.assert_called_with(bind=engine, autoflush=False, expire_on_commit=False)
    publisher.return_value.publish_run.assert_called_once_with(run_id=run_id, automatic=True)
    lock.commit.assert_called()


def test_current_preview_normal_listing_without_archive_event_can_be_verified(monkeypatch):
    from uuid import uuid4

    from app.modules.listing_rule_config import preview as preview_module
    from app.modules.listing_rule_config.automation import LifecycleDecision

    listing = SimpleNamespace(
        id=uuid4(),
        source_account_ref="synthetic-account",
        store_id="synthetic-store",
        item_id="synthetic-item",
        msku="A",
        lifecycle_status="稳定期",
        product_grade="B",
    )
    rows = _rows(False)
    totals = {row.business_date_la: Decimal("100") for row in rows}
    monkeypatch.setattr(preview_module, "_all_stores_day_ad_spend_totals", lambda *_: totals)
    monkeypatch.setattr(
        preview_module,
        "evaluate_listing",
        lambda *args, **kwargs: LifecycleDecision(
            stage="稳定期", reason="synthetic", valid_stock_days_30=30
        ),
    )
    for archive, expected in (
        (None, "verified_candidate"),
        (SimpleNamespace(is_archived=True), "upstream_unconfirmed"),
    ):
        session = MagicMock()
        session.scalar.side_effect = [listing, CUTOFF, archive]
        session.scalars.return_value.all.side_effect = [rows, []]
        result = preview_module.ListingEvaluationPreviewService(session).evaluate(
            listing_id=listing.id,
            account_refs=frozenset({listing.source_account_ref}),
            cutoff=CUTOFF,
            config=ListingGradeRuleConfig(),
            rule_version=2,
        )
        assert result.grade_publication_status == expected
        assert result.current_grade == "B"
        assert listing.product_grade == "B"
        session.commit.assert_not_called()


def test_batch_rejects_mismatched_cutoff_or_rule_before_writing():
    import pytest

    from app.modules.listing_rule_config.batch import ListingEvaluationBatchService
    from app.modules.listing_rule_config.models import ListingEvaluationRun

    for cutoff, version in ((CUTOFF - timedelta(days=1), 2), (CUTOFF, 1)):
        session = MagicMock()
        session.scalar.return_value = ListingEvaluationRun(
            schedule_date_cn=date(2026, 12, 8),
            cutoff_date_la=cutoff,
            rule_version=version,
            status="succeeded",
            batch_checkpoint=None,
        )
        with pytest.raises(ValueError, match="LISTING_EVALUATION_RUN_IDENTITY_MISMATCH"):
            ListingEvaluationBatchService(session).run_daily_diagnostic(
                schedule_date_cn=date(2026, 12, 8),
                cutoff_date_la=CUTOFF,
                expected_rule_version=2,
            )
        session.commit.assert_not_called()
        session.add.assert_not_called()


def test_legacy_batch_never_overwrites_checkpointed_run():
    import pytest

    from app.modules.listing_rule_config.batch import ListingEvaluationBatchService
    from app.modules.listing_rule_config.models import ListingEvaluationRun

    for status in ("running", "partial", "succeeded", "failed"):
        session = MagicMock()
        run = ListingEvaluationRun(
            schedule_date_cn=date(2026, 12, 8),
            cutoff_date_la=CUTOFF,
            rule_version=2,
            status=status,
            batch_checkpoint={"version": 1, "cursor": 50},
        )
        session.scalar.return_value = run
        with pytest.raises(ValueError, match="LISTING_BATCH_LEGACY_RETRY_BLOCKED"):
            ListingEvaluationBatchService(session).run_daily_diagnostic(
                schedule_date_cn=date(2026, 12, 8),
                cutoff_date_la=CUTOFF,
                expected_rule_version=2,
            )
        session.execute.assert_not_called()
        session.add.assert_not_called()
        session.commit.assert_not_called()
        assert run.status == status
        assert run.batch_checkpoint == {"version": 1, "cursor": 50}
