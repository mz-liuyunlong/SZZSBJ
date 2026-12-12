"""Isolated publication-plan tests; ORM execution requires separate PG tests."""

import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from app.modules.listing_rule_config.evaluation_engine import EvaluationResult
from app.modules.listing_rule_config.evaluation_publication import (
    _check_run,
    allowed_grades,
    assert_evaluation_write_target,
    build_plan,
    evidence_digest,
)
from app.modules.listing_rule_config.evaluation_rules import GradeDecision, StageDecision, Turnover

D = date(2026, 12, 8)
ID = UUID(int=1)
KEY = ("account", "store", "item", "sku")


def result(
    current="稳定期",
    old="A",
    target="滞销期",
    grade="E",
    action="publish",
    ready=True,
    low=True,
    pending=False,
    inferred=False,
    grade_stage=None,
):
    return EvaluationResult(
        listing_id=ID,
        cutoff=D,
        rule_version=2,
        current_stage=current,
        current_grade=old,
        stage_candidate=StageDecision(
            target,
            "TEST",
            ready,
            Turnover(7, 14, Decimal(1), Decimal(2), Decimal("0.142857"), low),
            owner_policy_pending=pending,
        ),
        grade_candidate=GradeDecision(grade, action, "TEST"),
        grade_on_stage=target if grade_stage is None else grade_stage,
        effective_days=(),
        missing_sales_dates=(),
        ambiguous_sales_dates=(),
        inferred_item_sales_dates=(D,) if inferred else (),
        financial_issues=(),
        startup_valid_days=None,
        repair_valid_days=None,
        stockout_observed_days=None,
        stockout_candidate_days=None,
        first_positive_date=None,
        first_positive_source=None,
        notes=(),
    )


class PublicationTest(unittest.TestCase):
    def test_e_and_stage_atomic(self):
        p = build_plan(result())
        self.assertEqual(
            (p.stage, p.change_stage, p.grade, p.grade_action), ("滞销期", True, "E", "publish")
        )

    def test_d_slow(self):
        self.assertEqual(build_plan(result(grade="D")).grade, "D")

    def test_recovery(self):
        p = build_plan(result("滞销期", "E", "稳定期", "A", low=False))
        self.assertEqual((p.stage, p.grade, p.grade_action), ("稳定期", "A", "publish"))

    def test_recovery_no_profit_data_clears_incompatible(self):
        p = build_plan(result("滞销期", "E", "稳定期", None, "pending", low=False))
        self.assertEqual((p.stage, p.grade, p.grade_action), ("稳定期", None, "clear"))

    def test_slow_pending_clears_old_a(self):
        p = build_plan(result(grade=None, action="pending"))
        self.assertEqual((p.stage, p.grade_action), ("滞销期", "clear"))

    def test_pending_d_still_compatible(self):
        self.assertEqual(
            build_plan(result(old="D", grade=None, action="pending")).grade_action, "keep"
        )

    def test_stockout_clear(self):
        p = build_plan(result(target="断货期", grade=None, action="clear"))
        self.assertTrue(p.change_stage)
        self.assertEqual(p.grade_action, "clear")

    def test_archive_clear(self):
        p = build_plan(result("已归档", "A", "已归档", None, "clear"))
        self.assertFalse(p.change_stage)
        self.assertEqual(p.grade_action, "clear")

    def test_testing_clear(self):
        self.assertEqual(
            build_plan(result("测品期", "D", "测品期", None, "clear")).grade_action, "clear"
        )

    def test_clearance_clear(self):
        self.assertEqual(
            build_plan(result("清货期", "E", "清货期", None, "clear")).grade_action, "clear"
        )

    def test_already_empty(self):
        self.assertFalse(build_plan(result("已归档", None, "已归档", None, "clear")).writes)

    def test_unrelated_inferred_stock_does_not_block_stage(self):
        p = build_plan(result(inferred=True))
        self.assertEqual((p.stage, p.grade_action), ("滞销期", "publish"))

    def test_candidate_depending_on_inferred_stock_cannot_change_stage(self):
        r = result(inferred=True, target="断货期", grade=None, action="clear")
        r = replace(r, stage_candidate=replace(r.stage_candidate, inferred_evidence=True))
        p = build_plan(r)
        self.assertEqual((p.stage, p.grade_action), ("稳定期", "keep"))

    def test_pending_policy_no_stage_change(self):
        self.assertFalse(build_plan(result(pending=True)).change_stage)

    def test_unready_no_stage_change(self):
        self.assertFalse(build_plan(result(ready=False)).change_stage)

    def test_e_not_allowed_in_startup(self):
        self.assertEqual(build_plan(result("启动期", None, "启动期", "E")).grade_action, "keep")

    def test_e_requires_low(self):
        self.assertEqual(
            build_plan(result("滞销期", None, "滞销期", "E", low=False)).grade_action, "keep"
        )

    def test_e_requires_verified_stage(self):
        self.assertEqual(
            build_plan(result("滞销期", None, "滞销期", "E", ready=False)).grade_action, "keep"
        )

    def test_e_from_independent_sales_not_blocked_by_unrelated_inference(self):
        self.assertEqual(
            build_plan(result("滞销期", None, "滞销期", "E", inferred=True)).grade_action, "publish"
        )

    def test_e_not_from_candidate_depending_on_unverified_stock(self):
        r = result("滞销期", None, "滞销期", "E", inferred=True)
        r = replace(r, stage_candidate=replace(r.stage_candidate, inferred_evidence=True))
        self.assertEqual(build_plan(r).grade_action, "keep")

    def test_grade_stage_mismatch(self):
        self.assertEqual(build_plan(result(grade_stage="稳定期")).grade_action, "clear")

    def test_unknown_stage(self):
        self.assertFalse(build_plan(result(None, None, None, None, "pending", ready=False)).writes)

    def test_unknown_enum(self):
        self.assertFalse(build_plan(result("unknown", "A")).writes)

    def test_digest_deterministic(self):
        x = result()
        self.assertEqual(evidence_digest(x, identity=KEY), evidence_digest(x, identity=KEY))

    def test_digest_scope(self):
        self.assertNotEqual(
            evidence_digest(result(), identity=KEY),
            evidence_digest(result(), identity=("other", *KEY[1:])),
        )

    def test_digest_cutoff_version(self):
        x = result()
        self.assertNotEqual(
            evidence_digest(x, identity=KEY),
            evidence_digest(replace(x, rule_version=3), identity=KEY),
        )

    def test_digest_grade(self):
        self.assertNotEqual(
            evidence_digest(result(), identity=KEY),
            evidence_digest(result(grade="D"), identity=KEY),
        )

    def test_run_exact(self):
        _check_run(SimpleNamespace(rule_version=2, cutoff_date_la=D), result())
        with self.assertRaises(ValueError):
            _check_run(SimpleNamespace(rule_version=3, cutoff_date_la=D), result())

    def test_grade_sets(self):
        self.assertEqual(allowed_grades("滞销期"), {"D", "E"})
        self.assertEqual(allowed_grades("启动期"), {"A", "B", "C", "D"})
        self.assertFalse(allowed_grades("断货期"))

    def test_guard(self):
        def session(database, host="localhost", backend="postgresql", query=None):
            u = SimpleNamespace(
                database=database, host=host, query=query or {}, get_backend_name=lambda: backend
            )
            return SimpleNamespace(get_bind=lambda: SimpleNamespace(url=u))

        assert_evaluation_write_target(session("listing_evaluation_test_123"))
        for s in (
            session("szzsbj_app"),
            session("listing_evaluation_test_123", "remote"),
            session("listing_evaluation_test_123", backend="sqlite"),
            session("listing_evaluation_test_123", query={"host": "remote"}),
        ):
            with self.assertRaises(RuntimeError):
                assert_evaluation_write_target(s)


if __name__ == "__main__":
    unittest.main()
