from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import MagicMock, patch
from uuid import UUID

from app.modules.listing_rule_config.clearance_workflow import ExitPlan
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.pass_workflow import (
    apply_pass,
    pass_marker,
    plan_pass,
)

KEY = ("account", "store", "item")
DAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 10, tzinfo=UTC)
MODULE = "app.modules.listing_rule_config.pass_workflow."
CYCLE = "app.modules.listing_rule_config.evaluation_cycle."


def decision(event="promotion_pass", **kw):
    return DecisionEvidence(
        **(dict(key=KEY, event=event, event_id="event-1", effective_at=NOW) | kw)
    )


def plan(**kw):
    return plan_pass(
        **(
            dict(
                decision=decision(),
                key=KEY,
                current_stage="打品期",
                proposed_stage="启动期",
                blocked=False,
                already_applied=False,
                cutoff=DAY,
            )
            | kw
        )
    )


class PassPlanTests(TestCase):
    def test_promotion_success(self):
        self.assertEqual((plan().action, plan().stage), ("apply", "启动期"))

    def test_testing_success(self):
        p = plan(decision=decision("testing_pass"), current_stage="测品期", proposed_stage="打品期")
        self.assertEqual((p.action, p.stage), ("apply", "打品期"))

    def test_pass_after_cutoff(self):
        self.assertEqual(plan(cutoff=date(2026, 12, 9)).reason, "EVENT_AFTER_CUTOFF")

    def test_wrong_identity(self):
        with self.assertRaisesRegex(ValueError, "PASS_SCOPE_MISMATCH"):
            plan(key=("account", "other", "item"))

    def test_duplicate_event_never_resets(self):
        self.assertEqual(plan(already_applied=True, current_stage="稳定期").stage, "稳定期")
        self.assertEqual(plan(already_applied=True).action, "none")

    def test_stage_already_present(self):
        self.assertEqual(plan(current_stage="启动期").reason, "PASS_STAGE_ALREADY_PRESENT")

    def test_mature_no_reset(self):
        self.assertEqual(plan(current_stage="稳定期").action, "pending")

    def test_protected(self):
        self.assertEqual(plan(blocked=True).action, "pending")

    def test_unverified(self):
        self.assertEqual(
            plan(decision=decision(effective_at=None)).reason, "PASS_EVIDENCE_UNVERIFIED"
        )

    def test_inconsistent_target(self):
        self.assertEqual(plan(proposed_stage="打品期").reason, "PASS_STAGE_NOT_VERIFIED")

    def test_marker_distinguishes_revision_and_identity(self):
        self.assertNotEqual(pass_marker(decision()), pass_marker(decision(event_id="event-2")))
        self.assertNotEqual(pass_marker(decision()), pass_marker(decision(key=("a", "b", "c"))))


class LocalWriterTests(TestCase):
    def fixture(self, stage="打品期", grade="B", **kw):
        listing = SimpleNamespace(
            source_account_ref=KEY[0],
            store_id=KEY[1],
            item_id=KEY[2],
            id=UUID(int=1),
            msku="MSKU",
            lifecycle_status=stage,
            product_grade=grade,
        )
        review = SimpleNamespace(
            **(
                dict(
                    decision=decision(),
                    exit=ExitPlan("none", "NO_FORCED"),
                    manual_locked=False,
                    pass_reason=None,
                    pass_stage="启动期",
                )
                | kw
            )
        )
        session = MagicMock()
        session.in_transaction.return_value = True
        session.scalar.return_value = False
        return listing, review, session

    def apply(self, listing, review, session):
        with (
            patch(MODULE + "assert_evaluation_write_target"),
            patch(CYCLE + "_load_listing", return_value=listing) as load,
            patch(CYCLE + "read_workflow", return_value=review),
        ):
            result = apply_pass(
                session, listing_id=listing.id, account_refs=frozenset({KEY[0]}), cutoff=DAY
            )
            self.assertTrue(load.call_args.kwargs["lock"])
            return result

    def test_writes_existing_history_without_commit_or_override(self):
        listing, review, s = self.fixture()
        self.assertEqual(self.apply(listing, review, s).action, "apply")
        self.assertEqual((listing.lifecycle_status, listing.product_grade), ("启动期", "B"))
        self.assertIn("biz_listing_lifecycle_manual_history", str(s.execute.call_args.args[0]))
        self.assertIn("previous_grade=B", s.execute.call_args.args[1]["reason"])
        s.flush.assert_called_once()
        s.commit.assert_not_called()

    def test_testing_old_grade_cleared_with_audit(self):
        listing, review, s = self.fixture(
            stage="测品期", grade="A", decision=decision("testing_pass"), pass_stage="打品期"
        )
        self.assertEqual(self.apply(listing, review, s).action, "apply")
        self.assertIsNone(listing.product_grade)
        self.assertIn("previous_grade=A", s.execute.call_args.args[1]["reason"])

    def test_duplicate_no_write(self):
        listing, review, s = self.fixture()
        s.scalar.return_value = True
        self.assertEqual(self.apply(listing, review, s).action, "none")
        s.execute.assert_not_called()
        s.flush.assert_not_called()

    def test_active_clearance_blocks(self):
        listing, review, s = self.fixture(
            exit=ExitPlan("pending", "RESULT_REVERSAL_REQUIRES_RECONCILIATION")
        )
        self.assertEqual(self.apply(listing, review, s).action, "pending")
        s.execute.assert_not_called()

    def test_database_guard_before_transaction(self):
        s = MagicMock()
        with patch(MODULE + "assert_evaluation_write_target", side_effect=RuntimeError("BLOCKED")):
            with self.assertRaisesRegex(RuntimeError, "BLOCKED"):
                apply_pass(s, listing_id=UUID(int=1), account_refs=frozenset(), cutoff=DAY)
        s.in_transaction.assert_not_called()

    def test_transaction_required(self):
        s = MagicMock()
        s.in_transaction.return_value = False
        with patch(MODULE + "assert_evaluation_write_target"):
            with self.assertRaisesRegex(RuntimeError, "EXPLICIT_TRANSACTION_REQUIRED"):
                apply_pass(s, listing_id=UUID(int=1), account_refs=frozenset(), cutoff=DAY)


if __name__ == "__main__":
    main()
