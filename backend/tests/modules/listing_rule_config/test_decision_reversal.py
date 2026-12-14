from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase

from app.modules.listing_rule_config.decision_reversal import (
    approved_reversal_eligible,
    is_forced_application,
    reversal_eligible,
)

KEY = ("a", "s", "i")


class ReversalTests(TestCase):
    def setUp(self):
        self.row = dict(
            id="request",
            source_account_ref="a",
            store_id="s",
            item_id="i",
            applicant_ref="system",
            note="LISTING_V3_FORCED:promotion_fail:" + "a" * 64,
            status="pending",
            approved_qty=None,
            sold_qty=0,
            approved_at=None,
            approved_date_la=None,
            approval_id="approval",
        )
        self.approval = dict(
            id="approval",
            status="submitted",
            approval_type="clearance_request",
            business_ref="request",
            source_account_ref="a",
            reviewed_at=None,
            reviewed_by=None,
        )

    def eligible(self, **overrides):
        return reversal_eligible(self.row | overrides, self.approval, key=KEY)

    def test_unapproved(self):
        self.assertTrue(self.eligible())

    def test_running(self):
        self.assertFalse(self.eligible(status="running"))

    def test_done(self):
        self.assertFalse(self.eligible(status="done"))

    def test_approved(self):
        self.assertFalse(self.eligible(approved_qty=1))

    def test_progress(self):
        self.assertFalse(self.eligible(sold_qty=1))

    def test_unknown_progress(self):
        self.assertFalse(self.eligible(sold_qty=None))

    def test_inconsistent_approval_time(self):
        self.assertFalse(self.eligible(approved_at="time"))

    def test_wrong_scope(self):
        self.assertFalse(self.eligible(store_id="another"))

    def test_operator_note(self):
        self.assertFalse(self.eligible(applicant_ref="123"))

    def test_infringement(self):
        self.assertFalse(self.eligible(note="LISTING_V3_FORCED:infringement:" + "a" * 64))

    def test_bad_marker(self):
        self.assertFalse(self.eligible(note="LISTING_V3_FORCED:promotion_fail:abc"))

    def test_approval_reviewed(self):
        self.approval["reviewed_by"] = "someone"
        self.assertFalse(self.eligible())

    def test_approval_already_approved(self):
        self.approval["status"] = "approved"
        self.assertFalse(self.eligible())

    def test_wrong_approval_link(self):
        self.approval["business_ref"] = "other"
        self.assertFalse(self.eligible())

    def test_ordinary_unchanged(self):
        self.assertFalse(is_forced_application({"applicant_ref": "123", "note": self.row["note"]}))
        self.assertFalse(is_forced_application({"applicant_ref": "system", "note": "ordinary"}))
        self.assertTrue(is_forced_application(self.row))


class ApprovedReversalTests(TestCase):
    def setUp(self):
        ReversalTests.setUp(self)
        self.when = datetime(2026, 12, 8, tzinfo=UTC)
        self.running = self.row | dict(
            status="running",
            approved_qty=20,
            sold_qty=3,
            approved_at=self.when,
            approved_date_la=date(2026, 12, 7),
            finished_at=None,
        )
        self.reviewed = self.approval | dict(
            status="approved", reviewed_at=self.when, reviewed_by="system"
        )
        self.decision = SimpleNamespace(
            key=KEY,
            event="promotion_pass",
            event_id="new",
            effective_at=self.when + timedelta(days=1),
        )
        self.manual = dict(stage="清货期", updated_by="system", reason="WFS清货审批通过 request")

    def running_ok(self, row=None, approval=None, decision=None, sold=4, manual=None):
        return approved_reversal_eligible(
            self.running if row is None else row,
            self.reviewed if approval is None else approval,
            key=KEY,
            decision=self.decision if decision is None else decision,
            sold=sold,
            manual=self.manual if manual is None else manual,
        )

    def test_running_can_terminate_with_progress(self):
        self.assertTrue(self.running_ok())

    def test_running_done_target(self):
        self.assertFalse(self.running_ok(sold=20))

    def test_saved_done_target(self):
        self.assertFalse(self.running_ok(row=self.running | {"sold_qty": 20}))

    def test_unknown_actual_progress(self):
        self.assertFalse(self.running_ok(sold=None))

    def test_ordinary_running(self):
        self.assertFalse(self.running_ok(row=self.running | {"applicant_ref": "123"}))

    def test_infringement_running(self):
        self.assertFalse(
            self.running_ok(
                row=self.running | {"note": "LISTING_V3_FORCED:infringement:" + "a" * 64}
            )
        )

    def test_already_finished(self):
        self.assertFalse(self.running_ok(row=self.running | {"status": "done"}))

    def test_old_decision(self):
        self.assertFalse(
            self.running_ok(
                decision=SimpleNamespace(
                    key=KEY, event="promotion_pass", event_id="old", effective_at=self.when
                )
            )
        )

    def test_unrelated_manual(self):
        self.assertFalse(self.running_ok(manual=self.manual | {"updated_by": "123"}))

    def test_non_system_approval(self):
        self.assertFalse(self.running_ok(approval=self.reviewed | {"reviewed_by": "123"}))

    def test_wrong_approval_link(self):
        self.assertFalse(self.running_ok(approval=self.reviewed | {"business_ref": "other"}))

    def test_scope(self):
        self.assertFalse(self.running_ok(row=self.running | {"store_id": "other"}))
