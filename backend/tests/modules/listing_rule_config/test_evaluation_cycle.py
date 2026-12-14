"""Orchestration and guard unit tests. No real database or network."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch
from uuid import UUID

from app.modules.listing_rule_config.clearance_workflow import ACTOR, event_marker
from app.modules.listing_rule_config.evaluation_cycle import (
    execute_evaluation_cycle,
    make_review,
    review_payload,
)
from app.modules.listing_rule_config.evaluation_engine import EvaluationResult
from app.modules.listing_rule_config.evaluation_rules import GradeDecision, StageDecision, Turnover
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence

KEY = ("a", "s", "i")
NOW = datetime(2026, 12, 10, tzinfo=UTC)
DAY = date(2026, 12, 8)
ID = UUID(int=1)


def review(event=None, **overrides):
    effective_at = overrides.pop("effective_at", NOW - timedelta(days=2))
    listing = SimpleNamespace(
        source_account_ref="a",
        store_id="s",
        item_id="i",
        product_tags_json=overrides.pop("tags", []),
        product_tags_match_status=overrides.pop("match", "matched"),
        lifecycle_status=overrides.pop("stage", "稳定期"),
    )
    return make_review(
        **(
            dict(
                decision=DecisionEvidence(
                    KEY, event, "event1" if event else None, effective_at if event else None
                ),
                listing=listing,
                archived=False,
                actual_stock=20,
                existing=None,
                manual_locked=False,
                methods=(),
            )
            | overrides
        )
    )


def result(**overrides):
    return EvaluationResult(
        **(
            dict(
                listing_id=ID,
                cutoff=DAY,
                rule_version=2,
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
            | overrides
        )
    )


class ReviewTests(TestCase):
    def test_no_event_allows_candidate(self):
        p = review_payload(result(), review(), scheduled_at=NOW)
        self.assertEqual(
            (p["candidate_stage"], p["candidate_grade"], p["grade_action"]),
            ("滞销期", "E", "publish"),
        )
        self.assertIs(p["publication_allowed"], False)

    def test_scope_cycle(self):
        p = review_payload(result(), review(), scheduled_at=NOW)
        self.assertEqual(
            (p["listing_id"], p["rule_version"], p["cutoff_la"], p["scheduled_at"]),
            (ID, 2, DAY, NOW),
        )

    def test_promotion_pass_separate(self):
        r = review("promotion_pass", stage="打品期")
        self.assertEqual(r.pass_stage, "启动期")
        self.assertTrue(r.blocks_calculation)
        p = review_payload(result(), r, scheduled_at=NOW)
        self.assertEqual(p["grade_action"], "workflow_pending")
        self.assertIsNone(p["proposed_grade"])
        self.assertIn("FIRST_WFS_SELLABLE_DATE_MISSING", p["blockers"])

    def test_promotion_pass_with_first_sellable_date_has_no_receipt_blocker(self):
        r = review("promotion_pass", stage="打品期")
        p = review_payload(result(first_positive_date=DAY), r, scheduled_at=NOW)
        self.assertNotIn("FIRST_WFS_SELLABLE_DATE_MISSING", p["blockers"])
        self.assertEqual(p["grade_action"], "workflow_pending")

    def test_testing_pass(self):
        self.assertEqual(review("testing_pass", stage="测品期").pass_stage, "打品期")

    def test_mature_pass_no_reset(self):
        self.assertFalse(review("promotion_pass").blocks_calculation)

    def test_manual_protected(self):
        r = review("promotion_pass", stage="打品期", manual_locked=True)
        self.assertFalse(r.blocks_calculation)
        self.assertIsNone(r.pass_stage)
        self.assertEqual(r.pass_reason, "MANUAL_STAGE_PROTECTED")

    def test_manual_stage_still_uses_verified_grade(self):
        from dataclasses import replace

        r = review("promotion_pass", stage="打品期", manual_locked=True)
        base = result()
        candidate = replace(
            base.stage_candidate, stage="打品期", reason="WORKFLOW_OR_MANUAL_PROTECTED"
        )
        verified = replace(
            base,
            current_stage="打品期",
            stage_candidate=candidate,
            grade_candidate=GradeDecision("B", "publish", "WEIGHTED_MARGIN"),
            grade_on_stage="打品期",
        )
        p = review_payload(verified, r, scheduled_at=NOW)
        self.assertEqual(p["proposed_stage"], "打品期")
        self.assertEqual(p["proposed_grade"], "B")
        self.assertEqual(p["grade_action"], "publish")
        self.assertNotIn("MANUAL_STAGE_PROTECTED", p["blockers"])
        self.assertFalse(p["publication_allowed"])

    def test_manual_stage_cannot_bypass_missing_financial_evidence(self):
        from dataclasses import replace

        r = review("promotion_pass", stage="打品期", manual_locked=True)
        base = result()
        candidate = replace(
            base.stage_candidate, stage="打品期", reason="WORKFLOW_OR_MANUAL_PROTECTED"
        )
        missing = replace(
            base,
            current_stage="打品期",
            stage_candidate=candidate,
            grade_candidate=GradeDecision(None, "pending", "GRADE_FINANCIAL_DATES_MISSING"),
            grade_on_stage="打品期",
            financial_issues=("GRADE_FINANCIAL_DATES_MISSING",),
        )
        p = review_payload(missing, r, scheduled_at=NOW)
        self.assertEqual(p["proposed_stage"], "打品期")
        self.assertNotEqual(p["grade_action"], "publish")
        self.assertIn("GRADE_FINANCIAL_DATES_MISSING", p["blockers"])

    def test_manual_lock_does_not_override_forced_clearance(self):
        for event in ("testing_fail", "promotion_fail"):
            with self.subTest(event=event):
                r = review(event, manual_locked=True, methods=("降价",))
                self.assertTrue(r.blocks_calculation)
                self.assertEqual(r.exit.action, "create_approve")
        r = review(
            "promotion_pass",
            manual_locked=True,
            tags=[{"label": "侵权产品"}],
            methods=("降价",),
        )
        self.assertTrue(r.blocks_calculation)
        self.assertEqual(r.exit.action, "create_approve")

    def test_manual_lock_does_not_override_pending_reversal(self):
        r = review(
            "promotion_pass",
            stage="清货期",
            manual_locked=True,
            existing={
                "status": "running",
                "note": event_marker(KEY, "promotion_fail", "previous"),
                "applicant_ref": ACTOR,
            },
        )
        self.assertTrue(r.blocks_calculation)
        self.assertEqual(r.exit.reason, "RESULT_REVERSAL_REQUIRES_RECONCILIATION")

    def test_forced_exit_blocks_rating(self):
        r = review("promotion_fail", methods=("降价",))
        self.assertEqual(r.exit.action, "create_approve")
        self.assertEqual(
            review_payload(result(), r, scheduled_at=NOW)["grade_action"], "workflow_pending"
        )

    def test_future_forced_event_is_pending_in_daily_preview(self):
        for event in ("testing_fail", "promotion_fail"):
            with self.subTest(event=event):
                r = review(event, methods=("降价",), effective_at=NOW)
                self.assertEqual(r.exit.action, "create_approve")
                p = review_payload(result(), r, scheduled_at=NOW)
                self.assertEqual(p["workflow_action"], "pending")
                self.assertEqual(p["workflow_reason"], "EVENT_AFTER_CUTOFF")
                self.assertIn("EVENT_AFTER_CUTOFF", p["blockers"])
                self.assertEqual(p["grade_action"], "workflow_pending")

    def test_future_pass_is_pending_in_daily_preview(self):
        for event, stage in (("testing_pass", "测品期"), ("promotion_pass", "打品期")):
            with self.subTest(event=event):
                r = review(event, stage=stage, effective_at=NOW)
                p = review_payload(result(), r, scheduled_at=NOW)
                self.assertEqual(p["workflow_action"], "pending")
                self.assertIsNone(p["workflow_stage"])
                self.assertEqual(p["workflow_reason"], "EVENT_AFTER_CUTOFF")
                self.assertIn("EVENT_AFTER_CUTOFF", p["blockers"])

    def test_same_la_date_forced_event_remains_actionable(self):
        from zoneinfo import ZoneInfo

        stamp = datetime(2026, 12, 8, 23, 59, tzinfo=ZoneInfo("America/Los_Angeles"))
        r = review("promotion_fail", methods=("降价",), effective_at=stamp)
        p = review_payload(result(), r, scheduled_at=NOW)
        self.assertEqual(p["workflow_action"], "create_approve")
        self.assertNotIn("EVENT_AFTER_CUTOFF", p["blockers"])

    def test_infringement_remains_immediate_despite_future_pass(self):
        r = review(
            "promotion_pass", tags=[{"label": "侵权产品"}], effective_at=NOW, methods=("降价",)
        )
        p = review_payload(result(), r, scheduled_at=NOW)
        self.assertEqual(p["workflow_action"], "create_approve")
        self.assertNotIn("EVENT_AFTER_CUTOFF", p["blockers"])

    def test_future_pass_does_not_block_manual_stage_rating(self):
        r = review("promotion_pass", stage="打品期", effective_at=NOW, manual_locked=True)
        p = review_payload(result(), r, scheduled_at=NOW)
        self.assertNotIn("EVENT_AFTER_CUTOFF", p["blockers"])
        self.assertNotEqual(p["grade_action"], "workflow_pending")

    def test_no_methods_blocked(self):
        r = review("testing_fail")
        self.assertEqual(r.exit.reason, "FORCED_CLEARANCE_METHOD_NOT_CONFIGURED")
        self.assertIn(r.exit.reason, review_payload(result(), r, scheduled_at=NOW)["blockers"])

    def test_zero_stock(self):
        self.assertEqual(review("promotion_fail", actual_stock=0).exit.action, "archive")

    def test_infringement_priority(self):
        r = review(
            "promotion_pass", stage="打品期", tags=[{"label": "侵权产品"}], methods=("降价",)
        )
        self.assertEqual(r.exit.action, "create_approve")
        self.assertIsNone(r.pass_stage)

    def test_infringement_unknown_tag(self):
        self.assertTrue(review(tags=[{"label": "侵权产品"}], match="pending").blocks_calculation)

    def test_existing_clearance_reversal(self):
        marker = event_marker(KEY, "promotion_fail", "previous")
        r = review(
            "promotion_pass",
            stage="清货期",
            existing={"status": "running", "note": marker, "applicant_ref": ACTOR},
        )
        self.assertTrue(r.blocks_calculation)
        self.assertEqual(r.exit.reason, "RESULT_REVERSAL_REQUIRES_RECONCILIATION")

    def test_unrelated_stock_inference_does_not_block_sales_candidate(self):
        p = review_payload(result(inferred_item_sales_dates=(DAY,)), review(), scheduled_at=NOW)
        self.assertEqual(
            (p["candidate_stage"], p["proposed_stage"], p["grade_action"]),
            ("滞销期", "滞销期", "publish"),
        )

    def test_inference_dependent_candidate_not_authorized(self):
        from dataclasses import replace

        r = result(inferred_item_sales_dates=(DAY,))
        r = replace(r, stage_candidate=replace(r.stage_candidate, inferred_evidence=True))
        p = review_payload(r, review(), scheduled_at=NOW)
        self.assertEqual(
            (p["candidate_stage"], p["proposed_stage"], p["grade_action"]),
            ("滞销期", "稳定期", "keep"),
        )

    def test_finance_blocker(self):
        p = review_payload(
            result(financial_issues=("GRADE_COST_INCOMPLETE",)), review(), scheduled_at=NOW
        )
        self.assertIn("GRADE_COST_INCOMPLETE", p["blockers"])

    def test_local_gate_runs_first(self):
        with patch(
            "app.modules.listing_rule_config.evaluation_cycle.assert_evaluation_write_target",
            side_effect=RuntimeError("BLOCKED"),
        ) as guard:
            with self.assertRaisesRegex(RuntimeError, "BLOCKED"):
                execute_evaluation_cycle(
                    object(), listing_ids=(ID,), account_refs=frozenset({"a"}), cycle=None
                )
            guard.assert_called_once()

    def test_transaction_required(self):
        with patch(
            "app.modules.listing_rule_config.evaluation_cycle.assert_evaluation_write_target"
        ):
            with self.assertRaisesRegex(RuntimeError, "EXPLICIT_TRANSACTION_REQUIRED"):
                execute_evaluation_cycle(
                    SimpleNamespace(in_transaction=lambda: False),
                    listing_ids=(ID,),
                    account_refs=frozenset({"a"}),
                    cycle=None,
                )

    def test_batch_bounds(self):
        with patch(
            "app.modules.listing_rule_config.evaluation_cycle.assert_evaluation_write_target"
        ):
            for ids in [(), (ID, ID), tuple(UUID(int=i) for i in range(51))]:
                with self.assertRaisesRegex(ValueError, "BATCH_INVALID"):
                    execute_evaluation_cycle(
                        SimpleNamespace(in_transaction=lambda: True),
                        listing_ids=ids,
                        account_refs=frozenset({"a"}),
                        cycle=None,
                    )


if __name__ == "__main__":
    main()
