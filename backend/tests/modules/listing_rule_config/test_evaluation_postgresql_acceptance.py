"""CI-only real PostgreSQL transaction acceptance; no marketplace or production access.

The financial/stock decision is a deterministic fixture, not production evidence.
The actual ORM writer, migrations, history, transaction and duplicate-cycle guard
are exercised. Source completeness and the full worker lease still need review.
"""

import os
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.core.config import AppEnvironment, get_settings, get_test_database_url
from app.modules.data_pages.lifecycle_manual import set_manual_lifecycle
from app.modules.data_pages.models import ListingManagementCurrentMart
from app.modules.listing_rule_config.calculation_cycle import CHINA, ListingCalculationCycle
from app.modules.listing_rule_config.clearance_workflow import ExitPlan
from app.modules.listing_rule_config.evaluation_cycle import (
    WorkflowReview,
    execute_evaluation_cycle,
)
from app.modules.listing_rule_config.evaluation_engine import EvaluationResult
from app.modules.listing_rule_config.evaluation_publication import (
    ListingEvaluationPublicationService,
    is_local_test_bind,
)
from app.modules.listing_rule_config.evaluation_rules import GradeDecision, StageDecision, Turnover
from app.modules.listing_rule_config.models import ListingEvaluationRun, ListingEvaluationSnapshot
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

pytestmark = pytest.mark.skipif(
    os.getenv("LISTING_EVALUATION_PG_CI") != "1",
    reason="Dedicated Listing PostgreSQL CI only; no local database required",
)
ACCOUNT = "listing-evaluation-ci"
REFS = frozenset({ACCOUNT})
MODULE = "app.modules.listing_rule_config.evaluation_cycle"


@pytest.fixture
def engine():
    cfg = get_settings()
    assert cfg.app_env is AppEnvironment.TEST
    url = get_test_database_url(cfg)
    assert is_local_test_bind(url) and url.database == "listing_evaluation_test_ci"
    assert url.host == "127.0.0.1" and url.port == 5432
    db = create_engine(url)
    try:
        with db.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == url.database
        yield db
    finally:
        db.dispose()


def seed(session, item):
    row = ListingManagementCurrentMart(
        id=uuid4(),
        source_account_ref=ACCOUNT,
        store_id="fixture-store",
        item_id=item,
        msku="CI-" + item,
        calculated_at=datetime.now(UTC),
        lifecycle_status="稳定期",
        product_grade="A",
    )
    session.add(row)
    session.flush()
    return row


def candidate(row, day):
    return EvaluationResult(
        listing_id=row.id,
        cutoff=day,
        rule_version=0,
        current_stage="稳定期",
        current_grade="A",
        stage_candidate=StageDecision(
            "滞销期",
            "WEIGHTED_DAILY_SALES_BELOW_THRESHOLD",
            True,
            Turnover(7, 14, Decimal(1), Decimal(2), Decimal("0.142857"), True),
        ),
        grade_candidate=GradeDecision("E", "publish", "LOW_TURNOVER_NONLOSS"),
        grade_on_stage="滞销期",
        effective_days=(),
        missing_sales_dates=(),
        ambiguous_sales_dates=(),
        inferred_item_sales_dates=(),
        financial_issues=(),
        startup_valid_days=None,
        repair_valid_days=None,
        stockout_observed_days=None,
        stockout_candidate_days=None,
        first_positive_date=None,
        first_positive_source=None,
        notes=(),
    )


def cycle_for(day):
    return ListingCalculationCycle(
        rule_version=0,
        config=ListingGradeRuleConfig(),
        scheduled_at=datetime(day.year, day.month, day.day, 22, 30, tzinfo=CHINA),
        cutoff_date_la=day,
    )


def run_cycle(session, row, cycle):
    review = WorkflowReview(
        DecisionEvidence(
            (row.source_account_ref, row.store_id, row.item_id),
            None,
            reason="NO_CONFIRMED_DECISION",
        ),
        ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"),
    )
    result = candidate(row, cycle.cutoff_date_la)
    with (
        patch(MODULE + ".read_workflow", return_value=review),
        patch.object(
            ListingEvaluationPublicationService,
            "_read",
            return_value=result,
        ),
    ):
        return execute_evaluation_cycle(
            session,
            listing_ids=(row.id,),
            account_refs=REFS,
            cycle=cycle,
        )


def test_real_publication_commit_and_duplicate_protection(engine):
    cycle = cycle_for(date(2026, 1, 12))
    with Session(engine) as session, session.begin():
        row = seed(session, "commit")
        row_id = row.id
        outcome = run_cycle(session, row, cycle)
        assert outcome["grade_published"] == 1
    with Session(engine) as session:
        row = session.get(ListingManagementCurrentMart, row_id)
        assert (row.lifecycle_status, row.product_grade) == ("滞销期", "E")
        snap = session.scalar(
            select(ListingEvaluationSnapshot).where(
                ListingEvaluationSnapshot.listing_id == row_id,
            )
        )
        assert snap.published and snap.grade_candidate == "E"
        history = session.scalar(
            text("""
            SELECT count(*) FROM biz_listing_lifecycle_auto_history
            WHERE source_account_ref=:account AND item_id='commit' AND new_stage='滞销期'
            AND first_positive_date_la IS NULL
        """),
            {"account": ACCOUNT},
        )
        assert history == 1
        with pytest.raises(RuntimeError, match="ALREADY_COMMITTED"):
            run_cycle(session, row, cycle)
        session.rollback()


def test_real_rollback_releases_cycle_slot(engine):
    cycle = cycle_for(date(2026, 1, 13))
    with Session(engine) as session:
        with pytest.raises(RuntimeError, match="FORCED_TEST_ROLLBACK"), session.begin():
            row = seed(session, "rollback")
            assert run_cycle(session, row, cycle)["grade_published"] == 1
            raise RuntimeError("FORCED_TEST_ROLLBACK")
    with Session(engine) as session, session.begin():
        assert (
            session.scalar(
                select(ListingEvaluationRun).where(
                    ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn,
                )
            )
            is None
        )
        assert (
            session.scalar(
                select(ListingManagementCurrentMart).where(
                    ListingManagementCurrentMart.item_id == "rollback",
                    ListingManagementCurrentMart.source_account_ref == ACCOUNT,
                )
            )
            is None
        )
        row = seed(session, "retry")
        assert run_cycle(session, row, cycle)["grade_published"] == 1


def test_real_manual_slow_stage_constraint(engine):
    with Session(engine) as session, session.begin():
        row_id = seed(session, "manual").id
    with Session(engine) as session:
        updated, unchanged = set_manual_lifecycle(
            session=session,
            listing_ids=[row_id],
            stage="滞销期",
            reason="CI manual stage",
            actor_ref="ci",
            account_refs=REFS,
        )
        assert (updated, unchanged) == (1, 0)
    with Session(engine) as session:
        assert session.get(ListingManagementCurrentMart, row_id).lifecycle_status == "滞销期"
        assert (
            session.scalar(
                text("""
            SELECT stage FROM biz_listing_lifecycle_manual_states
            WHERE source_account_ref=:account AND item_id='manual'
        """),
                {"account": ACCOUNT},
            )
            == "滞销期"
        )


def test_real_single_listing_failures_do_not_rollback_successes(engine):
    cycle = cycle_for(date(2026, 1, 14))
    with Session(engine) as session, session.begin():
        rows = sorted(
            [seed(session, f"isolate-{i}") for i in range(4)],
            key=lambda row: row.id,
        )
        ids = tuple(row.id for row in rows)
        good_ids = (ids[0], ids[3])
        diagnostic_failure, publication_failure = ids[1:3]
        results = {row.id: candidate(row, cycle.cutoff_date_la) for row in rows}
        publish = ListingEvaluationPublicationService.publish_snapshot

        def workflow(s, listing, account_refs, *, methods):
            if listing.id == diagnostic_failure:
                listing.lifecycle_status = "清货期"
                s.flush()
                raise ValueError("ITEM_FIXTURE_FAILURE")
            return WorkflowReview(
                DecisionEvidence(
                    (listing.source_account_ref, listing.store_id, listing.item_id),
                    None,
                    reason="NO_CONFIRMED_DECISION",
                ),
                ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"),
            )

        def read(_publisher, listing, run, startup_start=None):
            return results[listing.id]

        def publish_then_fail(publisher, *, snapshot_id, account_refs):
            plan = publish(publisher, snapshot_id=snapshot_id, account_refs=account_refs)
            snapshot = publisher.session.get(ListingEvaluationSnapshot, snapshot_id)
            if snapshot.listing_id == publication_failure:
                # Genuine PostgreSQL statement error after stage, grade and history writes.
                publisher.session.execute(text("SELECT 1 / 0"))
            return plan

        with (
            patch(MODULE + ".read_workflow", side_effect=workflow),
            patch.object(ListingEvaluationPublicationService, "_read", read),
            patch.object(
                ListingEvaluationPublicationService, "publish_snapshot", publish_then_fail
            ),
        ):
            outcome = execute_evaluation_cycle(
                session, listing_ids=ids, account_refs=REFS, cycle=cycle
            )
        assert outcome["examined"] == 4
        assert outcome["grade_published"] == outcome["stage_changes"] == 2
        assert outcome["failed"] == 2 and outcome["blocked"] == 0
        assert outcome["failed_listings"] == [
            {
                "listing_id": str(diagnostic_failure),
                "phase": "diagnostic",
                "error_code": "LISTING_ITEM_EXECUTION_FAILED",
            },
            {
                "listing_id": str(publication_failure),
                "phase": "publication",
                "error_code": "LISTING_ITEM_DATABASE_DATA_ERROR",
            },
        ]
    with Session(engine) as session:
        for listing_id in good_ids:
            row = session.get(ListingManagementCurrentMart, listing_id)
            assert (row.lifecycle_status, row.product_grade) == ("滞销期", "E")
        for listing_id in (diagnostic_failure, publication_failure):
            row = session.get(ListingManagementCurrentMart, listing_id)
            assert (row.lifecycle_status, row.product_grade) == ("稳定期", "A")
        run = session.scalar(
            select(ListingEvaluationRun).where(
                ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn
            )
        )
        assert run.status == "partial" and run.processed_listings == 4
        assert run.error_code == "LISTING_ITEM_EXECUTION_FAILED"
        snapshots = session.scalars(
            select(ListingEvaluationSnapshot).where(ListingEvaluationSnapshot.run_id == run.id)
        ).all()
        assert {snap.listing_id for snap in snapshots if snap.published} == set(good_ids)
        failed = [snap for snap in snapshots if snap.publication_status == "v3_failed"]
        assert len(failed) == 1 and failed[0].listing_id == publication_failure
        history_ids = set(
            session.scalars(
                text(
                    "SELECT listing_id FROM biz_listing_lifecycle_auto_history "
                    "WHERE cutoff_date_la=:day AND source_account_ref=:account"
                ),
                {"day": cycle.cutoff_date_la, "account": ACCOUNT},
            )
        )
        assert history_ids == set(good_ids)


def test_real_shared_consistency_failure_still_rolls_back_cycle(engine):
    cycle = cycle_for(date(2026, 1, 15))
    with Session(engine) as session:
        with pytest.raises(RuntimeError, match="V3_AD_TOTALS_CHANGED"), session.begin():
            row = seed(session, "global-rollback")
            with patch(
                MODULE + ".WindowTotalsCache.assert_unchanged",
                side_effect=RuntimeError("V3_AD_TOTALS_CHANGED_DURING_PUBLICATION"),
            ):
                run_cycle(session, row, cycle)
    with Session(engine) as session:
        assert session.scalar(
            select(ListingEvaluationRun).where(
                ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn
            )
        ) is None
        assert session.scalar(
            select(ListingManagementCurrentMart.id).where(
                ListingManagementCurrentMart.source_account_ref == ACCOUNT,
                ListingManagementCurrentMart.item_id == "global-rollback",
            )
        ) is None
