"""V3 forced-exit rules, replay and write-boundary unit tests."""

import unittest
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from app.modules.listing_rule_config.clearance_workflow import (
    ACTOR,
    ListingClearanceWorkflow,
    build_exit_plan,
    completion_verified,
    event_marker,
    forced_methods,
    infringement_tag,
    valid_qty,
)
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence

KEY = ("a", "s", "i")
NOW = datetime(2026, 12, 10, tzinfo=UTC)
DEC = DecisionEvidence(KEY, "promotion_fail", "event-1", NOW)
MARKER = event_marker(KEY, "promotion_fail", "event-1")


def plan(**kw):
    return build_exit_plan(
        **(
            dict(
                key=KEY,
                decision=DEC,
                provider_tags=[],
                tags_confirmed=True,
                actual_stock=20,
                archived=False,
                methods=("降价",),
            )
            | kw
        )
    )


def task(**kw):
    return dict(note=MARKER, applicant_ref=ACTOR, status="running", approved_qty=20) | kw


class ExitTests(unittest.TestCase):
    def test_positive_stock(self):
        self.assertEqual(plan().action, "create_approve")

    def test_zero_stock(self):
        self.assertEqual(plan(actual_stock=0).action, "archive")

    def test_unknown(self):
        self.assertEqual(plan(actual_stock=None).reason, "ACTUAL_STOCK_UNKNOWN")

    def test_fractional(self):
        self.assertEqual(plan(actual_stock=Decimal("0.5")).action, "pending")

    def test_negative(self):
        self.assertEqual(plan(actual_stock=-1).action, "pending")

    def test_bool(self):
        self.assertFalse(valid_qty(False))

    def test_qty(self):
        self.assertEqual(plan().qty, 20)

    def test_archived(self):
        self.assertEqual(plan(archived=True).reason, "ALREADY_ARCHIVED")

    def test_method_missing(self):
        self.assertEqual(plan(methods=()).reason, "FORCED_CLEARANCE_METHOD_NOT_CONFIGURED")

    def test_duplicate_method(self):
        self.assertEqual(plan(methods=("降价", "降价")).action, "pending")

    def test_bad_method(self):
        self.assertEqual(plan(methods=("unknown",)).action, "pending")

    def test_both_methods(self):
        self.assertEqual(plan(methods=("降价", "广告清货")).action, "create_approve")

    def test_testing_fail(self):
        self.assertEqual(
            plan(decision=DecisionEvidence(KEY, "testing_fail", "event-2", NOW)).source,
            "testing_fail",
        )

    def test_success(self):
        self.assertEqual(
            plan(decision=DecisionEvidence(KEY, "promotion_pass", "event-2", NOW)).action, "none"
        )

    def test_missing_timestamp(self):
        self.assertEqual(
            plan(decision=DecisionEvidence(KEY, "promotion_fail", "event-1")).action, "none"
        )

    def test_scope(self):
        with self.assertRaisesRegex(ValueError, "SCOPE"):
            plan(key=("b", "s", "i"))

    def test_own_pending(self):
        self.assertEqual(plan(existing=task(status="pending")).action, "approve")

    def test_own_running(self):
        self.assertEqual(plan(existing=task()).action, "reconcile")

    def test_own_done(self):
        self.assertEqual(plan(existing=task(status="done")).action, "verify_done")

    def test_own_rejected(self):
        self.assertEqual(plan(existing=task(status="rejected")).action, "pending")

    def test_foreign_task(self):
        self.assertEqual(
            plan(existing=task(note="ordinary")).reason, "EXISTING_CLEARANCE_NOT_OWNED_BY_EVENT"
        )

    def test_manual_task(self):
        self.assertEqual(plan(existing=task(applicant_ref="user")).action, "pending")

    def test_zero_stock_active(self):
        self.assertEqual(plan(actual_stock=0, existing=task()).action, "reconcile")

    def test_reversal(self):
        self.assertEqual(
            plan(
                decision=DecisionEvidence(KEY, "promotion_pass", "event-2", NOW), existing=task()
            ).reason,
            "RESULT_REVERSAL_REQUIRES_RECONCILIATION",
        )

    def test_tag_exact(self):
        self.assertTrue(infringement_tag([{"label": "侵权产品"}]))

    def test_tag_substring(self):
        self.assertFalse(infringement_tag([{"label": "非侵权产品"}]))

    def test_tag_wrong_shape(self):
        self.assertFalse(infringement_tag(["侵权产品"]))

    def test_tag_unverified(self):
        self.assertEqual(
            plan(provider_tags=[{"label": "侵权产品"}], tags_confirmed=False).reason,
            "INFRINGEMENT_TAG_MATCH_UNVERIFIED",
        )

    def test_tag_overrides(self):
        self.assertEqual(plan(provider_tags=[{"label": "侵权产品"}]).source, "infringement")

    def test_tag_create(self):
        self.assertEqual(plan(provider_tags=[{"label": "侵权产品"}]).action, "create_approve")

    def test_tag_default_method(self):
        self.assertEqual(
            plan(provider_tags=[{"label": "侵权产品"}], methods=()).action, "create_approve"
        )
        self.assertEqual(forced_methods("infringement", ()), ("降价",))

    def test_tag_never_ads(self):
        self.assertEqual(forced_methods("infringement", ("广告清货",)), ("降价",))
        self.assertEqual(forced_methods("promotion_fail", ("广告清货",)), ("广告清货",))

    def test_tag_owned_pending(self):
        marker = event_marker(KEY, "infringement", "provider-infringement-label")
        self.assertEqual(
            plan(
                provider_tags=[{"label": "侵权产品"}],
                existing=task(note=marker, status="pending", methods_json=["降价"]),
            ).action,
            "approve",
        )

    def test_tag_owned_pending_wrong_method(self):
        marker = event_marker(KEY, "infringement", "provider-infringement-label")
        self.assertEqual(
            plan(
                provider_tags=[{"label": "侵权产品"}],
                existing=task(note=marker, status="pending", methods_json=["广告清货"]),
            ).reason,
            "FORCED_METHOD_INVALID",
        )

    def test_tag_owned_running(self):
        marker = event_marker(KEY, "infringement", "provider-infringement-label")
        self.assertEqual(
            plan(provider_tags=[{"label": "侵权产品"}], existing=task(note=marker)).action,
            "reconcile",
        )

    def test_tag_owned_done(self):
        marker = event_marker(KEY, "infringement", "provider-infringement-label")
        self.assertEqual(
            plan(
                provider_tags=[{"label": "侵权产品"}], existing=task(note=marker, status="done")
            ).action,
            "verify_done",
        )
        self.assertTrue(
            completion_verified(row=task(note=marker, status="done"), marker=marker, sold=20)
        )

    def test_tag_unknown_stock(self):
        self.assertEqual(
            plan(provider_tags=[{"label": "侵权产品"}], actual_stock=None).reason,
            "ACTUAL_STOCK_UNKNOWN",
        )

    def test_tag_zero_archive(self):
        self.assertEqual(
            plan(provider_tags=[{"label": "侵权产品"}], actual_stock=0).action, "archive"
        )

    def test_tag_conflict_existing(self):
        self.assertEqual(
            plan(provider_tags=[{"label": "侵权产品"}], existing=task()).action, "pending"
        )

    def test_marker_stable(self):
        self.assertEqual(plan().marker, MARKER)

    def test_marker_unique(self):
        self.assertNotEqual(MARKER, event_marker(("a", "other", "i"), "promotion_fail", "event-1"))

    def test_invalid_event(self):
        with self.assertRaises(ValueError):
            event_marker(KEY, "ordinary", "event")


class CompletionTests(unittest.TestCase):
    def test_equal(self):
        self.assertTrue(completion_verified(row=task(), marker=MARKER, sold=20))

    def test_above(self):
        self.assertTrue(completion_verified(row=task(), marker=MARKER, sold=21))

    def test_below(self):
        self.assertFalse(completion_verified(row=task(status="done"), marker=MARKER, sold=19))

    def test_unknown(self):
        self.assertFalse(completion_verified(row=task(), marker=MARKER, sold=None))

    def test_infinite(self):
        self.assertFalse(completion_verified(row=task(), marker=MARKER, sold=float("inf")))

    def test_zero_target(self):
        self.assertFalse(completion_verified(row=task(approved_qty=0), marker=MARKER, sold=0))

    def test_pending(self):
        self.assertFalse(completion_verified(row=task(status="pending"), marker=MARKER, sold=20))

    def test_foreign(self):
        self.assertFalse(completion_verified(row=task(note="other"), marker=MARKER, sold=20))

    def test_actor(self):
        self.assertFalse(
            completion_verified(row=task(applicant_ref="user"), marker=MARKER, sold=20)
        )


class BoundaryTests(unittest.TestCase):
    @patch(
        "app.modules.listing_rule_config.clearance_workflow.assert_evaluation_write_target",
        side_effect=RuntimeError("guard"),
    )
    def test_guard_first(self, guard):
        with self.assertRaisesRegex(RuntimeError, "guard"):
            ListingClearanceWorkflow(object()).apply(key=KEY, account_refs=frozenset({"a"}))

    @patch("app.modules.listing_rule_config.clearance_workflow.assert_evaluation_write_target")
    def test_scope_denied(self, guard):
        with self.assertRaisesRegex(ValueError, "SCOPE"):
            ListingClearanceWorkflow(object()).apply(key=KEY, account_refs=frozenset({"b"}))

    @patch("app.modules.listing_rule_config.clearance_workflow.assert_evaluation_write_target")
    def test_transaction_required(self, guard):
        s = SimpleNamespace(in_transaction=lambda: False)
        with self.assertRaisesRegex(RuntimeError, "TRANSACTION"):
            ListingClearanceWorkflow(s).apply(key=KEY, account_refs=frozenset({"a"}))


class ForcedProgressTests(unittest.TestCase):
    def approval_pair(self):
        from uuid import uuid4

        application_id, approval_id = uuid4(), uuid4()
        row = task(
            id=application_id,
            approval_id=approval_id,
            source_account_ref=KEY[0],
            store_id=KEY[1],
            item_id=KEY[2],
            approved_at=NOW,
            approved_date_la=NOW.date(),
            sold_qty=Decimal("3"),
        )
        approval = dict(
            id=approval_id,
            approval_type="clearance_request",
            business_ref=str(application_id),
            source_account_ref=KEY[0],
            status="approved",
            reviewed_by=ACTOR,
            reviewed_at=NOW,
        )
        return row, approval

    def test_original_approval_identity_is_required(self):
        from app.modules.listing_rule_config.clearance_workflow import approved_system_request

        row, approval = self.approval_pair()
        self.assertTrue(approved_system_request(row, approval, key=KEY, marker=MARKER))
        for name, value in (
            ("business_ref", "another-application"),
            ("source_account_ref", "other-account"),
            ("approval_type", "other-type"),
            ("reviewed_by", "human"),
            ("reviewed_at", None),
            ("status", "submitted"),
            ("id", None),
        ):
            self.assertFalse(
                approved_system_request(row, approval | {name: value}, key=KEY, marker=MARKER)
            )
        self.assertFalse(approved_system_request(row, None, key=KEY, marker=MARKER))
        self.assertFalse(approved_system_request(row, approval, key=KEY, marker="foreign"))

    @patch("app.modules.clearance.service._event")
    def test_partial_progress_updates_existing_task_without_commit(self, event):
        from unittest.mock import MagicMock

        from app.modules.listing_rule_config.clearance_workflow import reconcile_forced_progress

        row, _ = self.approval_pair()
        session = MagicMock()
        self.assertTrue(reconcile_forced_progress(session, row=row, marker=MARKER, sold=7))
        self.assertEqual(session.execute.call_args.args[1], {"id": row["id"], "sold": Decimal(7)})
        self.assertNotIn("status='done'", str(session.execute.call_args.args[0]))
        self.assertEqual(event.call_args.args[2], "sales_reconciled")
        session.commit.assert_not_called()
        self.assertTrue(reconcile_forced_progress(session, row=row, marker=MARKER, sold=1))
        self.assertEqual(session.execute.call_args.args[1]["sold"], Decimal(1))

    @patch("app.modules.clearance.service._event")
    def test_invalid_repeated_complete_or_foreign_progress_is_not_written(self, event):
        from unittest.mock import MagicMock

        from app.modules.listing_rule_config.clearance_workflow import reconcile_forced_progress

        row, _ = self.approval_pair()
        session = MagicMock()
        for sold in (None, -1, float("nan"), float("inf"), 3, 20, 21):
            self.assertFalse(reconcile_forced_progress(session, row=row, marker=MARKER, sold=sold))
        self.assertFalse(reconcile_forced_progress(session, row=row, marker="other", sold=7))
        self.assertFalse(
            reconcile_forced_progress(session, row=row | {"status": "done"}, marker=MARKER, sold=7)
        )
        session.execute.assert_not_called()
        event.assert_not_called()
        session.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
