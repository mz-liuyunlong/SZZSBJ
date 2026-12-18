"""Deterministic V3 rules tests: no PostgreSQL, Redis, external API or fixtures."""

import unittest
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

from app.modules.listing_rule_config.evaluation_rules import (
    DayInput,
    FinancialInput,
    LifecycleInput,
    MixedProfitPolicy,
    Rules,
    calculate_turnover,
    evaluate_grade,
    evaluate_stage,
    resolve_inventory,
    workflow_intent,
)

END = date(2026, 12, 8)
R = Rules()


def stock_rows(values, stock=100):
    return [
        DayInput(END - timedelta(days=len(values) - 1 - i), D(stock), D(v))
        for i, v in enumerate(values)
    ]


def evidence(values, stock=100, rules=R):
    return resolve_inventory(stock_rows(values, stock), cutoff=END, rules=rules)


def money(sales, profit):
    return [
        FinancialInput(END - timedelta(days=13 - i), D(sales), D(profit), True) for i in range(14)
    ]


def mature(stage="稳定期", **kwargs):
    return LifecycleInput(stage, mature_verified=True, prior_wfs_verified=True, **kwargs)


class InventoryTests(unittest.TestCase):
    def test_real_snapshot_wins_and_no_double_debit(self):
        rows = [
            DayInput(END - timedelta(days=2), D(20), D(3)),
            DayInput(END - timedelta(days=1), None, D(5)),
            DayInput(END, D(100), D(2)),
        ]
        out = resolve_inventory(rows, cutoff=END, rules=R)
        self.assertEqual([x.effective_stock for x in out], [20, 15, 100])
        self.assertEqual([x.source for x in out], ["observed", "inferred", "observed"])

    def test_rolling_zero_sales_and_receipt(self):
        rows = [
            DayInput(END - timedelta(days=3), D(20), D(2)),
            DayInput(END - timedelta(days=2), None, D(5)),
            DayInput(END - timedelta(days=1), None, D(0)),
            DayInput(END, None, D(4), D(10)),
        ]
        out = resolve_inventory(rows, cutoff=END, rules=R)
        self.assertEqual([x.effective_stock for x in out], [20, 15, 15, 21])
        self.assertEqual(out[-1].anchor_day, END - timedelta(days=3))
        self.assertEqual(out[-1].inferred_days, 3)

    def test_conflict_breaks_chain(self):
        rows = [
            DayInput(END - timedelta(days=2), D(2), D(0)),
            DayInput(END - timedelta(days=1), None, D(3)),
            DayInput(END, None, D(0)),
        ]
        out = resolve_inventory(rows, cutoff=END, rules=R)
        self.assertIsNone(out[1].effective_stock)
        self.assertEqual(out[1].source, "conflict")
        self.assertEqual(out[2].source, "unknown")

    def test_missing_sales_not_zero(self):
        rows = [DayInput(END - timedelta(days=1), D(20), D(1)), DayInput(END, None, None)]
        self.assertIsNone(resolve_inventory(rows, cutoff=END, rules=R)[-1].effective_stock)

    def test_missing_calendar_day_not_zero(self):
        rows = [DayInput(END - timedelta(days=2), D(20), D(1)), DayInput(END, None, D(2))]
        out = resolve_inventory(rows, cutoff=END, rules=R)
        self.assertEqual(len(out), 3)
        self.assertIsNone(out[-1].effective_stock)

    def test_inference_cap(self):
        rows = [
            DayInput(END - timedelta(days=2), D(20), D(0)),
            DayInput(END - timedelta(days=1), None, D(1)),
            DayInput(END, None, D(1)),
        ]
        out = resolve_inventory(rows, cutoff=END, rules=replace(R, max_inferred_days=1))
        self.assertEqual(out[1].effective_stock, 19)
        self.assertEqual(out[-1].note, "INFERENCE_LIMIT")

    def test_duplicate_date_rejected(self):
        with self.assertRaises(ValueError):
            resolve_inventory([DayInput(END, D(5), D(0))] * 2, cutoff=END, rules=R)

    def test_future_snapshot_not_used(self):
        rows = [DayInput(END, D(3), D(0)), DayInput(END + timedelta(days=1), D(100), D(0))]
        self.assertEqual(len(resolve_inventory(rows, cutoff=END, rules=R)), 1)


class TurnoverTests(unittest.TestCase):
    def test_zero_sales_is_valid(self):
        t = calculate_turnover(evidence([0] * 14), cutoff=END, rules=R)
        self.assertEqual(
            (t.short_valid, t.medium_valid, t.weighted_daily, t.low), (7, 14, D(0), True)
        )

    def test_exact_threshold_is_normal(self):
        # 60/40 with integral units cannot yield exactly .3 in 7/14 days.
        # Use an attainable configured threshold to test equality precisely.
        rules = replace(R, low_turnover=D("0.4"))
        t = calculate_turnover(evidence([2] + [0] * 6 + [3] + [0] * 6), cutoff=END, rules=rules)
        self.assertEqual(t.weighted_daily, D("0.4"))
        self.assertFalse(t.low)
        self.assertTrue(
            calculate_turnover(evidence([2] + [0] * 6 + [2] + [0] * 6), cutoff=END, rules=R).low
        )
        self.assertFalse(
            calculate_turnover(evidence([4] + [0] * 6 + [2] + [0] * 6), cutoff=END, rules=R).low
        )

    def test_2_and_4_units_is_low(self):
        t = calculate_turnover(evidence([2] + [0] * 6 + [2] + [0] * 6), cutoff=END, rules=R)
        self.assertTrue(t.low)

    def test_low_inventory_does_not_change_sales_denominator(self):
        t = calculate_turnover(evidence([0] * 14, stock=5), cutoff=END, rules=R)
        self.assertEqual(
            (t.short_valid, t.medium_valid, t.weighted_daily, t.low), (7, 14, D(0), True)
        )

    def test_configurable_threshold(self):
        rows = evidence([1] * 14)
        self.assertFalse(calculate_turnover(rows, cutoff=END, rules=R).low)
        self.assertTrue(
            calculate_turnover(rows, cutoff=END, rules=replace(R, low_turnover=D("1.1"))).low
        )


class StageTests(unittest.TestCase):
    def stage(self, ctx, values, stock=100, rules=R):
        return evaluate_stage(ctx, evidence(values, stock, rules), cutoff=END, rules=rules)

    def test_protected_workflows(self):
        for stage in ["测品期", "打品期", "清货期", "已归档"]:
            self.assertEqual(self.stage(mature(stage), [0] * 30).stage, stage)

    def test_startup_waits_for_real_receipt(self):
        result = self.stage(LifecycleInput("启动期", prior_wfs_verified=True), [10] * 30)
        self.assertEqual(result.stage, "启动期")
        self.assertEqual(result.reason, "WAITING_FOR_FIRST_WFS_SELLABLE_DATE")

    def test_no_early_startup_exit(self):
        ctx = LifecycleInput(
            "启动期",
            prior_wfs_verified=True,
            startup_start=END - timedelta(days=28),
            startup_valid_days=29,
        )
        self.assertEqual(self.stage(ctx, [1] * 7 + [2] * 7 + [4] * 7 + [8] * 9).stage, "启动期")

    def test_startup_complete_zero_to_slow(self):
        ctx = LifecycleInput(
            "启动期",
            prior_wfs_verified=True,
            startup_start=END - timedelta(days=29),
            startup_valid_days=30,
        )
        self.assertEqual(self.stage(ctx, [0] * 30).stage, "滞销期")

    def test_mature_can_grow_again(self):
        self.assertEqual(
            self.stage(mature(), [1] * 9 + [2] * 7 + [4] * 7 + [8] * 7).stage, "上升期"
        )

    def test_wavy_normal_falls_back_to_stable(self):
        self.assertEqual(
            self.stage(mature("上升期"), [3] * 9 + [7] * 7 + [3] * 7 + [7] * 7).stage, "稳定期"
        )

    def test_decline(self):
        self.assertEqual(
            self.stage(mature(), [10] * 9 + [8] * 7 + [4] * 7 + [1] * 7).stage, "下滑期"
        )

    def test_mature_slow_recovers_immediately(self):
        self.assertEqual(self.stage(mature("滞销期"), [1] * 30).stage, "稳定期")

    def test_low_stock_priority(self):
        self.assertEqual(self.stage(mature(), [0] * 7, 5).stage, "断货期")
        self.assertEqual(self.stage(mature(), [0] * 6, 5).stage, "稳定期")

    def test_short_recovery_restores_slow(self):
        self.assertEqual(
            self.stage(
                mature("断货期", stockout_previous_stage="滞销期", stockout_recovery_days=24),
                [0] * 14,
            ).stage,
            "滞销期",
        )

    def test_long_recovery(self):
        self.assertEqual(
            self.stage(
                mature("断货期", stockout_previous_stage="稳定期", stockout_recovery_days=26),
                [0] * 14,
            ).stage,
            "修复期",
        )

    def test_long_evidence_survives_later_short(self):
        self.assertEqual(
            self.stage(
                mature(
                    "断货期",
                    stockout_previous_stage="稳定期",
                    stockout_recovery_days=7,
                    unaccepted_long_stockout=True,
                ),
                [0] * 14,
            ).stage,
            "修复期",
        )

    def test_startup_long_requires_decision(self):
        result = self.stage(
            mature("断货期", stockout_previous_stage="启动期", stockout_recovery_days=26), [0] * 14
        )
        self.assertFalse(result.ready)
        self.assertTrue(result.owner_policy_pending)

    def test_repair_complete_zero(self):
        self.assertEqual(
            self.stage(
                mature("修复期", repair_start=END - timedelta(days=14), repair_valid_days=15),
                [0] * 15,
            ).stage,
            "滞销期",
        )

    def test_repair_not_complete(self):
        self.assertEqual(
            self.stage(
                mature("修复期", repair_start=END - timedelta(days=13), repair_valid_days=14),
                [0] * 14,
            ).stage,
            "修复期",
        )

    def test_unrelated_inferred_stock_does_not_block_sales_stage(self):
        rows = stock_rows([0] * 14)
        rows[-1] = replace(rows[-1], observed_stock=None)
        d = evaluate_stage(
            mature(), resolve_inventory(rows, cutoff=END, rules=R), cutoff=END, rules=R
        )
        self.assertEqual(d.stage, "滞销期")
        self.assertFalse(d.inferred_evidence)
        self.assertTrue(d.ready)

    def test_stockout_dependent_on_inferred_stock_cannot_publish(self):
        rules = replace(R, max_inferred_days=1)
        rows = stock_rows([0] * 8, stock=5)
        rows[0] = replace(rows[0], observed_stock=D(20))
        rows[-1] = replace(rows[-1], observed_stock=None)
        d = evaluate_stage(
            mature(), resolve_inventory(rows, cutoff=END, rules=rules), cutoff=END, rules=rules
        )
        self.assertEqual(d.stage, "断货期")
        self.assertTrue(d.inferred_evidence)
        self.assertFalse(d.ready)

    def test_historical_mature_not_startup(self):
        self.assertEqual(self.stage(mature(None), [0] * 30).stage, "滞销期")


class GradeTests(unittest.TestCase):
    def grade(self, stage, sales, profit):
        return evaluate_grade(
            stage,
            money(sales, profit),
            cutoff=END,
            rules=R,
            turnover=calculate_turnover(evidence([0] * 14), cutoff=END, rules=R),
        )

    def test_abcd_thresholds(self):
        for profit, expected in [(16, "A"), (15, "B"), (10, "B"), (5, "C"), (4, "D"), (-1, "D")]:
            self.assertEqual(self.grade("稳定期", 100, profit).grade, expected)

    def test_e_overrides_a(self):
        d = self.grade("滞销期", 100, 25)
        self.assertEqual(d.grade, "E")
        self.assertEqual(d.weighted_margin, D(25))

    def test_e_zero_revenue(self):
        self.assertEqual(self.grade("滞销期", 0, 0).grade, "E")

    def test_slow_loss_d(self):
        self.assertEqual(self.grade("滞销期", 0, -1).grade, "D")

    def test_no_e_during_observation(self):
        for stage in ["打品期", "启动期", "修复期"]:
            self.assertEqual(self.grade(stage, 100, 25).grade, "A")

    def test_clear_grade_when_excluded(self):
        for stage in ["测品期", "断货期", "清货期", "已归档"]:
            self.assertEqual(self.grade(stage, 100, 25).action, "clear")

    def test_mixed_profit_unresolved(self):
        rows = money(100, 10)
        rows[-7:] = [replace(r, profit=D(-1)) for r in rows[-7:]]
        turn = calculate_turnover(evidence([0] * 14), cutoff=END, rules=R)
        self.assertEqual(
            evaluate_grade("滞销期", rows, cutoff=END, rules=R, turnover=turn).action, "pending"
        )
        self.assertEqual(
            evaluate_grade(
                "滞销期",
                rows,
                cutoff=END,
                rules=replace(R, mixed_profit=MixedProfitPolicy.ANY_LOSS),
                turnover=turn,
            ).grade,
            "D",
        )

    def test_recovered_turnover_cannot_publish_e(self):
        turn = calculate_turnover(evidence([1] * 14), cutoff=END, rules=R)
        self.assertEqual(
            evaluate_grade("滞销期", money(100, 25), cutoff=END, rules=R, turnover=turn).action,
            "pending",
        )

    def test_zero_short_activity_uses_medium_margin_only(self):
        rows = money(100, 20)
        rows[-7:] = [replace(r, sales=D(0), profit=D(0)) for r in rows[-7:]]
        decision = evaluate_grade("下滑期", rows, cutoff=END, rules=R)
        self.assertEqual((decision.grade, decision.reason), ("A", "MEDIUM_MARGIN_ONLY"))
        self.assertEqual(decision.weighted_margin, D(20))
        rows[-1] = replace(rows[-1], profit=D(-1))
        self.assertEqual(evaluate_grade("下滑期", rows, cutoff=END, rules=R).grade, "D")

    def test_no_revenue_no_activity_is_explicit_pending_outside_slow_stage(self):
        decision = self.grade("启动期", 0, 0)
        self.assertEqual((decision.action, decision.reason), ("pending", "NO_REVENUE_NO_ACTIVITY"))
        self.assertIsNone(decision.weighted_margin)

    def test_configured_minimum_days_with_fixed_calendar(self):
        rows = money(100, 25)
        # Four short-window and eight total verified observations suffice.
        partial = rows[3:7] + rows[10:14]
        result = evaluate_grade("稳定期", partial, cutoff=END, rules=R)
        self.assertEqual((result.grade, result.short_valid, result.medium_valid), ("A", 4, 8))
        self.assertEqual(
            evaluate_grade("稳定期", partial[:-1], cutoff=END, rules=R).action, "pending"
        )
        strict = replace(R, short_min_valid=5, medium_min_valid=9)
        self.assertEqual(
            evaluate_grade("稳定期", partial, cutoff=END, rules=strict).action, "pending"
        )

    def test_insufficient_financial_coverage(self):
        self.assertEqual(
            evaluate_grade("稳定期", money(100, 25)[:2], cutoff=END, rules=R).action, "pending"
        )


class WorkflowTests(unittest.TestCase):
    def test_three_exit_sources(self):
        for event in ["testing_fail", "promotion_fail", "infringement"]:
            zero = workflow_intent(event=event, confirmed_stock=D(0))
            positive = workflow_intent(event=event, confirmed_stock=D(100))
            self.assertEqual(zero.action, "archive")
            self.assertEqual(positive.action, "create_approved_clearance")
            self.assertEqual(positive.approved_qty, D(100))
            self.assertTrue(positive.auto_approve)
            self.assertTrue(positive.archive_after_completion)
            self.assertEqual(positive.compliance_disposal_only, event == "infringement")

    def test_unknown_stock_not_archived(self):
        self.assertEqual(workflow_intent(event="promotion_fail").action, "pending")

    def test_reuse_task(self):
        self.assertEqual(
            workflow_intent(
                event="promotion_fail", confirmed_stock=D(5), existing_active_clearance=True
            ).action,
            "reuse_clearance",
        )

    def test_confirmed_completion_auto_archive(self):
        self.assertEqual(
            workflow_intent(
                event="forced_clearance_completed", confirmed_completion_source="promotion_fail"
            ).action,
            "archive",
        )
        self.assertEqual(
            workflow_intent(
                event="forced_clearance_completed", confirmed_completion_source="ordinary"
            ).action,
            "pending",
        )

    def test_promotion_pass(self):
        self.assertEqual(workflow_intent(event="promotion_pass").stage, "启动期")

    def test_reversal_conflict(self):
        self.assertEqual(
            workflow_intent(event="promotion_pass", correction_conflict=True).action, "pending"
        )


if __name__ == "__main__":
    unittest.main()
