"""CI-only real PostgreSQL transaction acceptance; no marketplace or production access.

The financial/stock decision is a deterministic fixture, not production evidence.
The actual ORM writer, migrations, history, transaction and duplicate-cycle guard
are exercised. Source completeness and the full worker lease still need review.
"""

import os
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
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
    execute_batched_cycle,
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


def run_cycle(session, row, cycle, *, result=None, recompute=False):
    review = WorkflowReview(
        DecisionEvidence(
            (row.source_account_ref, row.store_id, row.item_id),
            None,
            reason="NO_CONFIRMED_DECISION",
        ),
        ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"),
    )
    result = result if result is not None else candidate(row, cycle.cutoff_date_la)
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
            recompute=recompute,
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
        stale_snapshots = []

        def workflow(s, listing, account_refs, *, methods, cutoff=None, startup_days=None):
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

        def read(_publisher, listing, run, startup_start=None, *, account_refs=None):
            return results[listing.id]

        def publish_then_fail(publisher, *, snapshot_id, account_refs):
            plan = publish(publisher, snapshot_id=snapshot_id, account_refs=account_refs)
            snapshot = publisher.session.get(ListingEvaluationSnapshot, snapshot_id)
            if snapshot.listing_id == publication_failure:
                # Retain the reloaded ORM identity through the savepoint rollback.
                assert snapshot.published and snapshot.publication_status == "v3_applied"
                stale_snapshots.append(snapshot)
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
        assert len(stale_snapshots) == 1
        assert not stale_snapshots[0].published
        assert stale_snapshots[0].publication_status == "v3_failed"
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
        assert {snap.listing_id for snap in snapshots} == set(ids)
        assert {snap.listing_id for snap in snapshots if snap.published} == set(good_ids)
        failed = {
            snap.listing_id: snap for snap in snapshots if snap.publication_status == "v3_failed"
        }
        assert set(failed) == {diagnostic_failure, publication_failure}
        diagnostic = failed[diagnostic_failure]
        published_failure = failed[publication_failure]
        assert not diagnostic.published and not published_failure.published
        assert "V3_WORKFLOW_REASON:LISTING_ITEM_EXECUTION_FAILED" in diagnostic.evidence_json
        assert "V3_WORKFLOW_STAGE_AFTER:稳定期" in diagnostic.evidence_json
        assert "LISTING_ITEM_DATABASE_DATA_ERROR" in published_failure.evidence_json
        assert any(e.startswith("V3_DIAGNOSTIC_SHA256:") for e in published_failure.evidence_json)
        for snapshot in failed.values():
            assert not any(e.startswith("V3_APPLIED_") for e in snapshot.evidence_json)
        # A genuinely published snapshot must never be changed to failed.
        published = next(snap for snap in snapshots if snap.published)
        with pytest.raises(RuntimeError, match="LISTING_FAILED_SNAPSHOT_INVARIANT"):
            ListingEvaluationPublicationService(session).mark_failed_snapshot(
                snapshot_id=published.id,
                run_id=run.id,
                listing_id=published.listing_id,
                account_refs=REFS,
                error_code="LISTING_ITEM_DATABASE_DATA_ERROR",
            )
        session.refresh(published)
        assert published.published and published.publication_status == "v3_applied"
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
        assert (
            session.scalar(
                select(ListingEvaluationRun).where(
                    ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn
                )
            )
            is None
        )
        assert (
            session.scalar(
                select(ListingManagementCurrentMart.id).where(
                    ListingManagementCurrentMart.source_account_ref == ACCOUNT,
                    ListingManagementCurrentMart.item_id == "global-rollback",
                )
            )
            is None
        )


def test_real_batched_commit_and_resume_after_interruption(engine):
    from app.modules.listing_rule_config.task_center import LOCK_IDS

    cycle = cycle_for(date(2026, 1, 16))
    with Session(engine) as seed_session, seed_session.begin():
        rows = sorted(
            [seed(seed_session, f"checkpoint-{i}") for i in range(5)],
            key=lambda row: row.id,
        )
        ids = tuple(row.id for row in rows)
        results = {row.id: candidate(row, cycle.cutoff_date_la) for row in rows}

    def workflow(s, listing, account_refs, *, methods, cutoff=None, startup_days=None):
        return WorkflowReview(
            DecisionEvidence(
                (listing.source_account_ref, listing.store_id, listing.item_id),
                None,
                reason="NO_CONFIRMED_DECISION",
            ),
            ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"),
        )

    def read(_publisher, listing, run, startup_start=None, *, account_refs=None):
        return results[listing.id]

    def interrupt_second_batch(result, counts):
        if counts["examined"] == 4:
            raise RuntimeError("TEST_INTERRUPTED_BEFORE_BATCH_COMMIT")

    def no_new_scope():
        raise AssertionError("Retry must use the original frozen scope")

    with engine.connect() as connection:
        for key in LOCK_IDS:
            connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
        connection.commit()
        try:
            with (
                patch(MODULE + ".read_workflow", side_effect=workflow),
                patch.object(ListingEvaluationPublicationService, "_read", read),
            ):
                with Session(bind=connection, expire_on_commit=False) as session:
                    session.begin()
                    with pytest.raises(RuntimeError, match="TEST_INTERRUPTED"):
                        execute_batched_cycle(
                            session,
                            cycle=cycle,
                            load_scope=lambda: (ids, REFS),
                            batch_size=2,
                            on_batch=interrupt_second_batch,
                        )
                    session.rollback()
                # A separate connection sees only the first committed batch.
                with Session(engine) as observer:
                    run = observer.scalar(
                        select(ListingEvaluationRun).where(
                            ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn
                        )
                    )
                    run_id = run.id
                    assert run.status == "running" and run.processed_listings == 2
                    assert run.batch_checkpoint["cursor"] == 2
                    for i, listing_id in enumerate(ids):
                        row = observer.get(ListingManagementCurrentMart, listing_id)
                        expected = ("滞销期", "E") if i < 2 else ("稳定期", "A")
                        assert (row.lifecycle_status, row.product_grade) == expected
                with Session(bind=connection, expire_on_commit=False) as session:
                    session.begin()
                    outcome = execute_batched_cycle(
                        session, cycle=cycle, load_scope=no_new_scope, batch_size=2
                    )
                    assert outcome["run_id"] == str(run_id)
                    assert outcome["examined"] == outcome["grade_published"] == 5
                    session.commit()
        finally:
            connection.execute(text("SELECT pg_advisory_unlock_all()"))
            connection.commit()
    with Session(engine) as observer:
        run = observer.get(ListingEvaluationRun, run_id)
        assert run.status == "succeeded" and run.attempt_count == 2
        assert run.batch_checkpoint["cursor"] == 5
        snapshots = observer.scalars(
            select(ListingEvaluationSnapshot).where(ListingEvaluationSnapshot.run_id == run_id)
        ).all()
        assert len(snapshots) == 5
        assert all(snapshot.published for snapshot in snapshots)
        history = observer.scalar(
            text(
                "SELECT count(*) FROM biz_listing_lifecycle_auto_history "
                "WHERE cutoff_date_la=:day AND source_account_ref=:account"
            ),
            {"day": cycle.cutoff_date_la, "account": ACCOUNT},
        )
        assert history == 5


def test_real_batched_shared_totals_change_preserves_prior_commit(engine):
    from app.modules.listing_rule_config.task_center import LOCK_IDS

    cycle = cycle_for(date(2026, 1, 17))
    with Session(engine) as session, session.begin():
        rows = sorted(
            [seed(session, f"shared-{i}") for i in range(3)],
            key=lambda row: row.id,
        )
        ids = tuple(row.id for row in rows)
        results = {row.id: candidate(row, cycle.cutoff_date_la) for row in rows}

    def workflow(s, listing, account_refs, *, methods, cutoff=None, startup_days=None):
        return WorkflowReview(
            DecisionEvidence(
                (listing.source_account_ref, listing.store_id, listing.item_id),
                None,
                reason="NO_CONFIRMED_DECISION",
            ),
            ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"),
        )

    def read(_publisher, listing, run, startup_start=None, *, account_refs=None):
        return results[listing.id]

    totals = {}
    with engine.connect() as connection:
        for key in LOCK_IDS:
            connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
        connection.commit()
        try:
            with (
                Session(bind=connection, expire_on_commit=False) as session,
                patch(MODULE + ".read_workflow", side_effect=workflow),
                patch.object(ListingEvaluationPublicationService, "_read", read),
                patch(MODULE + "._shared_totals", side_effect=lambda *_: dict(totals)),
            ):
                session.begin()

                def change_after_first_batch(result, counts):
                    totals["2026-01-17"] = "100"

                with pytest.raises(RuntimeError, match="LISTING_BATCH_SHARED_TOTALS_CHANGED"):
                    execute_batched_cycle(
                        session,
                        cycle=cycle,
                        load_scope=lambda: (ids, REFS),
                        batch_size=2,
                        on_batch=change_after_first_batch,
                    )
                session.rollback()
        finally:
            connection.execute(text("SELECT pg_advisory_unlock_all()"))
            connection.commit()
    with Session(engine) as observer:
        run = observer.scalar(
            select(ListingEvaluationRun).where(
                ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn
            )
        )
        assert run.status == "running" and run.batch_checkpoint["cursor"] == 2
        assert observer.get(ListingManagementCurrentMart, ids[0]).product_grade == "E"
        assert observer.get(ListingManagementCurrentMart, ids[2]).product_grade == "A"


def test_real_production_size_batches_isolate_item_and_resume(engine):
    """4000 synthetic Listings, real ORM writes and PostgreSQL commit boundaries."""
    from time import monotonic

    from app.modules.listing_rule_config.task_center import LOCK_IDS

    cycle = cycle_for(date(2026, 1, 18))
    size = 4000
    with Session(engine) as session, session.begin():
        rows = [
            ListingManagementCurrentMart(
                id=uuid4(),
                source_account_ref=ACCOUNT,
                store_id="scale-store",
                item_id=f"scale-{i}",
                msku=f"CI-scale-{i}",
                calculated_at=datetime.now(UTC),
                lifecycle_status="稳定期",
                product_grade="A",
            )
            for i in range(size)
        ]
        session.add_all(rows)
        session.flush()
        rows.sort(key=lambda row: row.id)
        ids = tuple(row.id for row in rows)
        results = {row.id: candidate(row, cycle.cutoff_date_la) for row in rows}
    failed_id = ids[2000]
    publish = ListingEvaluationPublicationService.publish_snapshot
    batch_times = []
    last = monotonic()

    def workflow(s, listing, account_refs, *, methods, cutoff=None, startup_days=None):
        return WorkflowReview(
            DecisionEvidence(
                (listing.source_account_ref, listing.store_id, listing.item_id),
                None,
                reason="NO_CONFIRMED_DECISION",
            ),
            ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"),
        )

    def read(_publisher, listing, run, startup_start=None, *, account_refs=None):
        return results[listing.id]

    def publish_with_bad_item(publisher, *, snapshot_id, account_refs):
        plan = publish(publisher, snapshot_id=snapshot_id, account_refs=account_refs)
        snapshot = publisher.session.get(ListingEvaluationSnapshot, snapshot_id)
        if snapshot.listing_id == failed_id:
            publisher.session.execute(text("SELECT 1 / 0"))
        return plan

    def observe_batch(result, counts):
        nonlocal last
        now = monotonic()
        batch_times.append(now - last)
        last = now
        assert 0 < result["examined"] <= 50
        if counts["examined"] == 2100 and len(batch_times) == 42:
            raise RuntimeError("SCALE_INTERRUPTED_BEFORE_COMMIT")

    def forbidden_rescope():
        raise AssertionError("Resume must not enumerate a different scope")

    started = monotonic()
    with engine.connect() as connection:
        for key in LOCK_IDS:
            connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
        connection.commit()
        try:
            with (
                patch(MODULE + ".read_workflow", side_effect=workflow),
                patch.object(ListingEvaluationPublicationService, "_read", read),
                patch.object(
                    ListingEvaluationPublicationService, "publish_snapshot", publish_with_bad_item
                ),
            ):
                with Session(bind=connection, autoflush=False, expire_on_commit=False) as session:
                    session.begin()
                    with pytest.raises(RuntimeError, match="SCALE_INTERRUPTED"):
                        execute_batched_cycle(
                            session,
                            cycle=cycle,
                            load_scope=lambda: (ids, REFS),
                            on_batch=observe_batch,
                        )
                    session.rollback()
                with Session(engine) as observer:
                    run = observer.scalar(
                        select(ListingEvaluationRun).where(
                            ListingEvaluationRun.schedule_date_cn == cycle.schedule_date_cn
                        )
                    )
                    run_id = run.id
                    assert run.batch_checkpoint["cursor"] == 2050
                    assert run.grade_candidate_count == 2049
                    assert run.batch_checkpoint["counts"]["failed"] == 1
                    for key, expected in (
                        (ids[1999], "E"),
                        (failed_id, "A"),
                        (ids[2049], "E"),
                        (ids[2050], "A"),
                    ):
                        assert observer.get(ListingManagementCurrentMart, key).product_grade == (
                            expected
                        )
                last = monotonic()
                with Session(bind=connection, autoflush=False, expire_on_commit=False) as session:
                    session.begin()
                    outcome = execute_batched_cycle(
                        session,
                        cycle=cycle,
                        load_scope=forbidden_rescope,
                        on_batch=observe_batch,
                    )
                    assert outcome["run_id"] == str(run_id)
                    assert outcome["examined"] == size
                    assert outcome["grade_published"] == size - 1
                    assert outcome["stage_changes"] == size - 1
                    assert outcome["failed"] == 1
                    assert outcome["failed_listings"][0]["listing_id"] == str(failed_id)
                    session.commit()
        finally:
            connection.execute(text("SELECT pg_advisory_unlock_all()"))
            connection.commit()

    with Session(engine) as observer:
        run = observer.get(ListingEvaluationRun, run_id)
        assert run.status == "partial" and run.attempt_count == 2
        assert run.batch_checkpoint["cursor"] == size
        snapshots = observer.scalars(
            select(ListingEvaluationSnapshot).where(ListingEvaluationSnapshot.run_id == run_id)
        ).all()
        assert len(snapshots) == size
        assert sum(snap.published for snap in snapshots) == size - 1
        failed = [snap for snap in snapshots if snap.publication_status == "v3_failed"]
        assert len(failed) == 1 and failed[0].listing_id == failed_id
        assert not failed[0].published
        assert "LISTING_ITEM_DATABASE_DATA_ERROR" in failed[0].evidence_json
        assert not any(e.startswith("V3_APPLIED_") for e in failed[0].evidence_json)
        history = observer.scalar(
            text(
                "SELECT count(*) FROM biz_listing_lifecycle_auto_history "
                "WHERE cutoff_date_la=:day AND source_account_ref=:account"
            ),
            {"day": cycle.cutoff_date_la, "account": ACCOUNT},
        )
        assert history == size - 1
        grades = observer.execute(
            select(
                ListingManagementCurrentMart.id, ListingManagementCurrentMart.product_grade
            ).where(ListingManagementCurrentMart.store_id == "scale-store")
        ).all()
        assert len(grades) == size
        assert all(grade == ("A" if key == failed_id else "E") for key, grade in grades)
    print(
        f"LISTING_SCALE size={size} batches={len(batch_times)} "
        f"elapsed_seconds={monotonic() - started:.2f} "
        f"max_batch_seconds={max(batch_times):.2f}"
    )
    assert len(batch_times) == 81
    assert max(batch_times) < 300


def test_same_la_cutoff_replaces_one_result_and_rolls_back_failure(engine):
    scheduled = cycle_for(date(2026, 1, 19))
    # The China date can change while the business cutoff remains the same.
    next_cn_day = replace(
        scheduled, scheduled_at=scheduled.scheduled_at + timedelta(days=1)
    )
    with Session(engine) as session, session.begin():
        row = seed(session, "manual-rerun")
        row_id = row.id
        outcome = run_cycle(session, row, scheduled)
        assert outcome["grade_published"] == 1
        run_id = outcome["run_id"]
        snap_id = session.scalar(
            select(ListingEvaluationSnapshot.id).where(
                ListingEvaluationSnapshot.listing_id == row_id
            )
        )
    with Session(engine) as session, session.begin():
        row = session.get(ListingManagementCurrentMart, row_id)
        loss = replace(
            candidate(row, scheduled.cutoff_date_la),
            current_stage=row.lifecycle_status,
            current_grade=row.product_grade,
            grade_candidate=GradeDecision("D", "publish", "LOW_TURNOVER_LOSS"),
        )
        outcome = run_cycle(session, row, next_cn_day, result=loss, recompute=True)
        assert outcome["run_id"] == run_id
        assert outcome["grade_published"] == 1 and outcome["stage_changes"] == 0
    with Session(engine) as session, session.begin():
        row = session.get(ListingManagementCurrentMart, row_id)
        assert (row.lifecycle_status, row.product_grade) == ("滞销期", "D")
        # Fail during actual reread, after the old daily record was selected.
        with (
            patch.object(
                ListingEvaluationPublicationService,
                "_read",
                side_effect=ValueError("TEST_DAILY_RECALCULATION_FAILURE"),
            ),
            patch(
                MODULE + ".read_workflow",
                return_value=WorkflowReview(
                    DecisionEvidence(
                        (row.source_account_ref, row.store_id, row.item_id),
                        None,
                        reason="NO_CONFIRMED_DECISION",
                    ),
                    ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"),
                ),
            ),
            pytest.raises(RuntimeError, match="LISTING_DAILY_RECALCULATION_FAILED"),
        ):
            execute_evaluation_cycle(
                session,
                listing_ids=(row_id,),
                account_refs=REFS,
                cycle=next_cn_day,
                recompute=True,
            )
        assert session.get(ListingManagementCurrentMart, row_id).product_grade == "D"
        assert session.get(ListingEvaluationSnapshot, snap_id).grade_candidate == "D"
    with Session(engine) as session, session.begin():
        row = session.get(ListingManagementCurrentMart, row_id)
        recovered = replace(
            candidate(row, scheduled.cutoff_date_la),
            current_stage=row.lifecycle_status,
            current_grade=row.product_grade,
            stage_candidate=StageDecision(
                "稳定期",
                "GROWTH_DECLINE_OR_STABLE_FALLBACK",
                True,
                Turnover(7, 14, Decimal(7), Decimal(14), Decimal(1), False),
            ),
            grade_candidate=GradeDecision("C", "publish", "WEIGHTED_MARGIN"),
            grade_on_stage="稳定期",
        )
        outcome = run_cycle(session, row, next_cn_day, result=recovered, recompute=True)
        assert outcome["run_id"] == run_id
        assert outcome["grade_published"] == 1 and outcome["stage_changes"] == 1
    with Session(engine) as session:
        row = session.get(ListingManagementCurrentMart, row_id)
        assert (row.lifecycle_status, row.product_grade) == ("稳定期", "C")
        runs = session.scalars(
            select(ListingEvaluationRun).where(
                ListingEvaluationRun.cutoff_date_la == scheduled.cutoff_date_la,
                ListingEvaluationRun.is_canonical.is_(True),
            )
        ).all()
        assert len(runs) == 1 and str(runs[0].id) == run_id
        snaps = session.scalars(
            select(ListingEvaluationSnapshot).where(
                ListingEvaluationSnapshot.listing_id == row_id
            )
        ).all()
        assert len(snaps) == 1 and snaps[0].id == snap_id and snaps[0].grade_candidate == "C"
        history = session.execute(
            text("""
                SELECT previous_stage,new_stage FROM biz_listing_lifecycle_auto_history
                WHERE listing_id=:id ORDER BY created_at,id
            """),
            {"id": row_id},
        ).all()
        assert history == [("稳定期", "稳定期")]
        followups = session.scalar(
            text("SELECT count(*) FROM biz_listing_grade_follow_up_tasks WHERE listing_id=:id"),
            {"id": row_id},
        )
        assert followups == 1
