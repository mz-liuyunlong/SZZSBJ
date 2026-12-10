"""V3 isolated task result and retry slot contract; no actual database."""

from types import SimpleNamespace
from unittest import TestCase

from app.modules.listing_rule_config.evaluation_cycle import (
    assert_cycle_slot_available,
    task_center_counts,
)


class TaskResultTests(TestCase):
    def outcome(self, **changes):
        return (
            dict(
                examined=5,
                stage_changes=2,
                grade_published=2,
                grade_cleared=1,
                workflow_exit_changes=1,
                blocked=2,
                failed=0,
                **{},
            )
            | changes
        )

    def test_pending_is_preserved(self):
        self.assertEqual(task_center_counts(self.outcome())["blocked"], 2)

    def test_success_no_pending(self):
        self.assertEqual(task_center_counts(self.outcome(blocked=0))["blocked"], 0)

    def test_invalid_negative(self):
        with self.assertRaisesRegex(RuntimeError, "COUNTER_INVALID"):
            task_center_counts(self.outcome(blocked=-1))

    def test_invalid_boolean(self):
        with self.assertRaisesRegex(RuntimeError, "COUNTER_INVALID"):
            task_center_counts(self.outcome(blocked=True))

    def test_invalid_excess(self):
        with self.assertRaisesRegex(RuntimeError, "COUNTER_INVALID"):
            task_center_counts(self.outcome(blocked=6))

    def test_invalid_combined_grades(self):
        with self.assertRaisesRegex(RuntimeError, "COUNTER_INVALID"):
            task_center_counts(self.outcome(grade_published=5, grade_cleared=1))

    def test_failed_and_blocked_are_distinct(self):
        self.assertEqual(task_center_counts(self.outcome(failed=2))["failed"], 2)
        with self.assertRaisesRegex(RuntimeError, "COUNTER_INVALID"):
            task_center_counts(self.outcome(failed=4))

    def test_absent_slot_allows_retry_after_rollback(self):
        self.assertIsNone(assert_cycle_slot_available(None))

    def test_committed_success_preserved(self):
        with self.assertRaisesRegex(RuntimeError, "ALREADY_COMMITTED"):
            assert_cycle_slot_available(SimpleNamespace(status="succeeded"))

    def test_committed_partial_preserved(self):
        with self.assertRaisesRegex(RuntimeError, "ALREADY_COMMITTED"):
            assert_cycle_slot_available(SimpleNamespace(status="partial"))

    def test_other_existing_runs_not_overwritten(self):
        for status in ("running", "queued", "failed", "unknown"):
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, "SLOT_OCCUPIED"):
                assert_cycle_slot_available(SimpleNamespace(status=status))
