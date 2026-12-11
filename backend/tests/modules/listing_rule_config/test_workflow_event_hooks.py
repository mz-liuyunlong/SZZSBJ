import sys
from datetime import UTC, datetime
from types import ModuleType, SimpleNamespace
from unittest import TestCase, main
from unittest.mock import MagicMock, patch
from uuid import UUID

from app.modules.listing_rule_config.clearance_workflow import ExitPlan
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.pass_workflow import PassOutcome
from app.modules.listing_rule_config.schemas import ListingEvaluationOptions
from app.modules.listing_rule_config.workflow_event_hooks import (
    active_evaluation_options,
    apply_new_product_event,
)

KEY = ("a", "s", "i")
NOW = datetime(2026, 12, 10, 4, tzinfo=UTC)  # Dec 9 LA
MOD = "app.modules.listing_rule_config.workflow_event_hooks."


class ConfigTests(TestCase):
    def test_default_empty(self):
        self.assertEqual(ListingEvaluationOptions().forced_clearance_methods, [])

    def test_methods_validate(self):
        self.assertEqual(
            ListingEvaluationOptions(
                forced_clearance_methods=["降价", "广告清货"]
            ).forced_clearance_methods,
            ["降价", "广告清货"],
        )

    def test_invalid_method(self):
        with self.assertRaises(ValueError):
            ListingEvaluationOptions(forced_clearance_methods=["unknown"])

    def test_duplicates_rejected(self):
        with self.assertRaises(ValueError):
            ListingEvaluationOptions(forced_clearance_methods=["降价", "降价"])


class HooksTests(TestCase):
    def setUp(self):
        self.s = MagicMock()
        self.s.in_transaction.return_value = True
        self.s.scalar.return_value = True
        self.listing = SimpleNamespace(
            source_account_ref="a", store_id="s", item_id="i", id=UUID(int=1)
        )
        self.options = ListingEvaluationOptions(forced_clearance_methods=["降价"])
        self.review = SimpleNamespace(
            exit=ExitPlan("none", "NO_FORCED"),
            pass_reason=None,
            pass_stage="启动期",
            decision=DecisionEvidence(KEY, "promotion_pass", "x", NOW),
        )

    def test_non_session_skips(self):
        self.assertIsNone(active_evaluation_options(self.s, now=NOW))
        self.s.scalar.assert_not_called()

    def test_disabled_hook_no_queries(self):
        with patch(MOD + "active_evaluation_options", return_value=None):
            self.assertIsNone(
                apply_new_product_event(self.s, key=KEY, account_refs=frozenset({"a"}), now=NOW)
            )
        self.s.scalar.assert_not_called()
        self.s.flush.assert_not_called()

    def test_scope_guard(self):
        with patch(MOD + "active_evaluation_options", return_value=self.options):
            with self.assertRaisesRegex(ValueError, "WORKFLOW_SCOPE_DENIED"):
                apply_new_product_event(self.s, key=KEY, account_refs=frozenset({"b"}), now=NOW)

    def test_transaction_guard(self):
        self.s.in_transaction.return_value = False
        with patch(MOD + "active_evaluation_options", return_value=self.options):
            with self.assertRaisesRegex(RuntimeError, "TRANSACTION_REQUIRED"):
                apply_new_product_event(self.s, key=KEY, account_refs=frozenset({"a"}), now=NOW)

    def invoke(self):
        repo = ModuleType("app.modules.clearance.repository")
        repo.find_listing = MagicMock(return_value=self.listing)
        task = ModuleType("app.modules.listing_rule_config.task_center")
        task.LOCK_IDS = (2406251074, 2406251026)
        with (
            patch.dict(sys.modules, {repo.__name__: repo, task.__name__: task}),
            patch(MOD + "active_evaluation_options", return_value=self.options),
            patch(
                "app.modules.listing_rule_config.evaluation_cycle.read_workflow",
                return_value=self.review,
            ) as read,
            patch(
                "app.modules.listing_rule_config.pass_workflow.apply_pass",
                return_value=PassOutcome("apply", "CONFIRMED_PASS", "启动期"),
            ) as passed,
            patch(
                (
                    "app.modules.listing_rule_config.clearance_workflow."
                    "ListingClearanceWorkflow.apply"
                ),
                return_value=ExitPlan("approved", "SYSTEM_APPROVED"),
            ) as clear,
        ):
            out = apply_new_product_event(self.s, key=KEY, account_refs=frozenset({"a"}), now=NOW)
            self.s.commit.assert_not_called()
            return out, read, passed, clear, repo.find_listing

    def test_pass_current_la_day(self):
        out, read, passed, clear, find = self.invoke()
        self.assertEqual(out["stage"], "启动期")
        self.assertEqual(passed.call_args.kwargs["cutoff"].isoformat(), "2026-12-09")
        self.assertTrue(find.call_args.kwargs["lock"])
        clear.assert_not_called()
        self.assertEqual(read.call_args.kwargs["methods"], ("降价",))
        self.s.flush.assert_called_once()

    def test_failure_delegates(self):
        self.review.exit = ExitPlan("create_approve", "CONFIRMED_FORCED_EXIT")
        out, _, passed, clear, _ = self.invoke()
        self.assertEqual(out["action"], "approved")
        passed.assert_not_called()
        self.assertEqual(clear.call_args.kwargs["methods"], ("降价",))

    def test_pending_no_write(self):
        self.review.exit = ExitPlan("pending", "COMPLIANT_DISPOSAL_REQUIRED")
        out, _, passed, clear, _ = self.invoke()
        self.assertEqual(out["reason"], "COMPLIANT_DISPOSAL_REQUIRED")
        passed.assert_not_called()
        clear.assert_not_called()

    def test_busy_lock(self):
        self.s.scalar.return_value = False
        with self.assertRaisesRegex(RuntimeError, "ALREADY_RUNNING"):
            self.invoke()
        self.s.flush.assert_not_called()

    def test_reversal_not_auto_written(self):
        self.review.pass_stage = None
        self.review.pass_reason = "RESULT_REVERSAL_REQUIRES_RECONCILIATION"
        out, _, passed, clear, _ = self.invoke()
        self.assertEqual(out["action"], "pending")
        passed.assert_not_called()
        clear.assert_not_called()

    def test_unknown_decision_pending(self):
        self.review.pass_stage = None
        self.review.decision = DecisionEvidence(KEY, None, reason="TRACKING_RESULT_CONFLICT")
        out, _, passed, clear, _ = self.invoke()
        self.assertEqual(out["reason"], "TRACKING_RESULT_CONFLICT")
        passed.assert_not_called()
        clear.assert_not_called()


if __name__ == "__main__":
    main()
