"""Isolated workflow evidence and plan tests; no database calls."""

import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS

from app.modules.listing_rule_config.new_product_workflow import (
    ReceiptEvidence,
    plan_decision,
    receipt_start,
    resolve_decision,
)

KEY = ("a", "s", "i")
IDENTITY = dict(zip(("source_account_ref", "store_id", "item_id"), KEY, strict=False))
T = datetime(2026, 12, 1, 12, tzinfo=UTC)
D = Decimal


def manual(result="打品成功", version=1, when=T, **kw):
    return NS(
        **(dict(IDENTITY, id="manual", decision=result, version=version, decided_at=when) | kw)
    )


def event(rev, before, after, when=T, **kw):
    return NS(
        **(
            dict(
                IDENTITY,
                id=str(rev),
                event_type="tracking_decision",
                created_at=when,
                payload_json={"version": rev, "decision": after, "before": {"decision": before}},
            )
            | kw
        )
    )


def resolve(**kw):
    return resolve_decision(
        **(
            dict(
                key=KEY,
                assessment=None,
                current_result=None,
                current_result_at=None,
                manual=None,
                events=[],
            )
            | kw
        )
    )


RECEIPT_DEFAULT_QTY = D(20)


def receipt(
    when=T + timedelta(days=1), qty=RECEIPT_DEFAULT_QTY, verified=True, key=KEY, ref="receipt-1"
):
    return ReceiptEvidence(key, when, qty, ref, verified)


class DecisionTests(unittest.TestCase):
    def test_assessment_pass(self):
        self.assertEqual(
            resolve(
                assessment={"decision": "passed", "actor_id": "user", "confirmed_at": T.isoformat()}
            ).event,
            "testing_pass",
        )

    def test_assessment_fail(self):
        self.assertEqual(
            resolve(
                assessment={"decision": "failed", "actor_id": "user", "confirmed_at": T.isoformat()}
            ).event,
            "testing_fail",
        )

    def test_missing_assessment_timestamp(self):
        self.assertIsNone(resolve(assessment={"decision": "failed", "actor_id": "user"}).event)

    def test_no_decision(self):
        self.assertIsNone(resolve().event)

    def test_manual_first_pass(self):
        self.assertEqual(resolve(manual=manual()).effective_at, T)

    def test_manual_result_takes_precedence_over_old_assessment(self):
        self.assertEqual(
            resolve(
                manual=manual("打品失败"),
                assessment={
                    "decision": "passed",
                    "actor_id": "user",
                    "confirmed_at": T.isoformat(),
                },
            ).event,
            "promotion_fail",
        )

    def test_projection_conflict(self):
        self.assertEqual(
            resolve(manual=manual("打品失败"), current_result="打品成功").reason,
            "TRACKING_RESULT_CONFLICT",
        )

    def test_revision_failure_to_success_uses_transition(self):
        later = T + timedelta(days=5)
        r = resolve(
            manual=manual(version=2, when=later),
            current_result="打品成功",
            current_result_at=T,
            events=[event(1, None, "打品失败"), event(2, "打品失败", "打品成功", later)],
        )
        self.assertEqual((r.effective_at, r.event_id), (later, "tracking-event:2"))

    def test_same_result_revision_does_not_reset(self):
        later = T + timedelta(days=5)
        r = resolve(
            manual=manual(version=2, when=later),
            current_result="打品成功",
            events=[event(1, None, "打品成功"), event(2, "打品成功", "打品成功", later)],
        )
        self.assertEqual(r.effective_at, T)

    def test_success_failure_success_resets(self):
        t2 = T + timedelta(days=1)
        t3 = T + timedelta(days=2)
        r = resolve(
            manual=manual(version=3, when=t3),
            events=[
                event(1, None, "打品成功"),
                event(2, "打品成功", "打品失败", t2),
                event(3, "打品失败", "打品成功", t3),
            ],
        )
        self.assertEqual(r.effective_at, t3)

    def test_historical_import_accepts_both_results_without_note_prefix(self):
        for result, expected in (("打品成功", "promotion_pass"), ("打品失败", "promotion_fail")):
            note = "历史复盘说明"
            row = manual(result, reason=note, rule_version=0)
            old = event(
                1,
                None,
                result,
                payload_json={"version": 1, "decision": result, "reason": note, "rule_version": 0},
            )
            resolved = resolve(manual=row, events=[old])
            self.assertEqual((resolved.event, resolved.effective_at), (expected, T))
            self.assertEqual(resolved.legacy_imported_success, result == "打品成功")
            row.reason = "不一致"
            self.assertIsNone(resolve(manual=row, events=[old]).event)

    def test_historical_same_result_edit_retains_original_event(self):
        note = "原始复盘说明"
        later = T + timedelta(days=5)
        initial = {"version": 1, "decision": "打品成功", "reason": note, "rule_version": 0}
        revised = {**initial, "version": 2, "before": initial}
        row = manual(version=2, when=later, reason=note, rule_version=0)
        events = [
            event(1, None, "打品成功", payload_json=initial),
            event(2, "打品成功", "打品成功", later, payload_json=revised),
        ]
        resolved = resolve(manual=row, events=events)
        self.assertEqual((resolved.event_id, resolved.effective_at), ("tracking-event:1", T))
        self.assertTrue(resolved.legacy_imported_success)
        revised["before"] = {**initial, "version": 0}
        self.assertIsNone(resolve(manual=row, events=events).event)

    def test_missing_revision_history_blocks(self):
        self.assertIsNone(resolve(manual=manual(version=2)).event)

    def test_duplicate_revision_blocks(self):
        self.assertEqual(
            resolve(
                manual=manual(), events=[event(1, None, "打品成功"), event(1, None, "打品成功")]
            ).reason,
            "DUPLICATE_TRACKING_REVISION",
        )

    def test_stale_event_blocks(self):
        self.assertEqual(
            resolve(manual=manual(version=2), events=[event(1, None, "打品成功")]).reason,
            "TRACKING_EVENT_NOT_CURRENT",
        )

    def test_cross_store_event_rejected(self):
        with self.assertRaisesRegex(ValueError, "EVENT_SCOPE_MISMATCH"):
            resolve(manual=manual(), events=[event(1, None, "打品成功", store_id="other")])

    def test_cross_store_manual_rejected(self):
        with self.assertRaisesRegex(ValueError, "TRACKING_SCOPE_MISMATCH"):
            resolve(manual=manual(store_id="other"))

    def test_approved_review(self):
        r = resolve(
            current_result="打品成功",
            approved_review=NS(
                id="review", status="approved", proposed_result="打品成功", reviewed_at=T
            ),
        )
        self.assertEqual(r.event_id, "tracking-review:review")

    def test_unapproved_review_blocks(self):
        self.assertIsNone(
            resolve(
                current_result="打品成功",
                approved_review=NS(
                    id="r", status="submitted", proposed_result="打品成功", reviewed_at=T
                ),
            ).event
        )

    def test_projection_without_authority_blocks(self):
        self.assertIsNone(resolve(current_result="打品成功", current_result_at=T).event)


class NewLinkStartupTests(unittest.TestCase):
    def test_only_unprotected_new_link_can_initialize(self):
        from app.modules.listing_rule_config.clearance_workflow import ExitPlan
        from app.modules.listing_rule_config.evaluation_cycle import WorkflowReview
        from app.modules.listing_rule_config.workflow_event_hooks import _new_startup_eligible

        cutoff = date(2026, 12, 10)
        decision = resolve()
        review = WorkflowReview(decision, ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT"))
        args = dict(first_wfs=None, active_clearance=False, cutoff=cutoff)
        self.assertTrue(_new_startup_eligible(review, **args))
        self.assertFalse(_new_startup_eligible(review, **(args | {"active_clearance": True})))
        self.assertFalse(_new_startup_eligible(review, **(args | {"first_wfs": cutoff})))
        locked = WorkflowReview(decision, review.exit, manual_locked=True)
        self.assertFalse(_new_startup_eligible(locked, **args))
        archived = WorkflowReview(decision, ExitPlan("none", "ALREADY_ARCHIVED"))
        self.assertFalse(_new_startup_eligible(archived, **args))
        failed = WorkflowReview(resolve(manual=manual("打品失败")), review.exit)
        self.assertFalse(_new_startup_eligible(failed, **args))
        pending = WorkflowReview(decision, ExitPlan("pending", "SKU_DECISION_EVIDENCE_PENDING"))
        self.assertFalse(_new_startup_eligible(pending, **args))


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.d = resolve(manual=manual())
        self.cut = date(2026, 12, 10)

    def test_missing_receipt(self):
        self.assertIsNone(receipt_start(self.d, [], cutoff=self.cut))

    def test_actual_receipt(self):
        self.assertEqual(receipt_start(self.d, [receipt()], cutoff=self.cut), date(2026, 12, 2))

    def test_old_stock_not_receipt(self):
        self.assertIsNone(receipt_start(self.d, [receipt(when=T)], cutoff=self.cut))

    def test_unverified_receipt(self):
        self.assertIsNone(receipt_start(self.d, [receipt(verified=False)], cutoff=self.cut))

    def test_zero_quantity(self):
        self.assertIsNone(receipt_start(self.d, [receipt(qty=D(0))], cutoff=self.cut))

    def test_future_receipt(self):
        self.assertIsNone(
            receipt_start(self.d, [receipt(when=T + timedelta(days=15))], cutoff=self.cut)
        )

    def test_first_receipt(self):
        self.assertEqual(
            receipt_start(
                self.d, [receipt(when=T + timedelta(days=5)), receipt()], cutoff=self.cut
            ),
            date(2026, 12, 2),
        )

    def test_wrong_identity(self):
        with self.assertRaisesRegex(ValueError, "RECEIPT_SCOPE_MISMATCH"):
            receipt_start(self.d, [receipt(key=("a", "other", "i"))], cutoff=self.cut)

    def test_failure_never_starts(self):
        self.assertIsNone(
            receipt_start(resolve(manual=manual("打品失败")), [receipt()], cutoff=self.cut)
        )

    def test_la_date(self):
        self.assertEqual(
            receipt_start(
                self.d, [receipt(when=datetime(2026, 12, 2, 1, tzinfo=UTC))], cutoff=self.cut
            ),
            date(2026, 12, 1),
        )


class PlanTests(unittest.TestCase):
    def test_pass_enters_startup_immediately(self):
        self.assertEqual(
            plan_decision(resolve(manual=manual()), current_stage="打品期", archived=False).stage,
            "启动期",
        )

    def test_pass_preserves_mature_stage(self):
        self.assertEqual(
            plan_decision(resolve(manual=manual()), current_stage="稳定期", archived=False).action,
            "none",
        )

    def test_pass_preserves_existing_startup(self):
        self.assertEqual(
            plan_decision(resolve(manual=manual()), current_stage="启动期", archived=False).action,
            "none",
        )

    def test_repeated_event_noop(self):
        self.assertEqual(
            plan_decision(
                resolve(manual=manual()),
                current_stage="稳定期",
                archived=False,
                already_applied=True,
            ).reason,
            "EVENT_ALREADY_APPLIED",
        )

    def test_reversal_pending_when_clearance_active(self):
        self.assertEqual(
            plan_decision(
                resolve(manual=manual()),
                current_stage="清货期",
                archived=False,
                active_clearance=True,
            ).action,
            "pending",
        )

    def test_reversal_pending_when_archived(self):
        self.assertEqual(
            plan_decision(resolve(manual=manual()), current_stage="已归档", archived=True).action,
            "pending",
        )

    def test_fail_stock_zero(self):
        self.assertEqual(
            plan_decision(
                resolve(manual=manual("打品失败")),
                current_stage="打品期",
                archived=False,
                confirmed_stock=D(0),
            ).action,
            "archive",
        )

    def test_fail_stock_positive(self):
        r = plan_decision(
            resolve(manual=manual("打品失败")),
            current_stage="打品期",
            archived=False,
            confirmed_stock=D(10),
        )
        self.assertEqual(
            (r.action, r.approved_qty, r.auto_approve), ("create_approved_clearance", D(10), True)
        )

    def test_fail_unknown_stock(self):
        self.assertEqual(
            plan_decision(
                resolve(manual=manual("打品失败")), current_stage="打品期", archived=False
            ).action,
            "pending",
        )

    def test_fail_existing_clearance(self):
        self.assertEqual(
            plan_decision(
                resolve(manual=manual("打品失败")),
                current_stage="清货期",
                archived=False,
                confirmed_stock=D(10),
                active_clearance=True,
            ).action,
            "reuse_clearance",
        )


if __name__ == "__main__":
    unittest.main()
