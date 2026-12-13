from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.modules.listing_rule_config.evaluation_engine import HistoryEvidence, evaluate_rows
from app.modules.listing_rule_config.evaluation_publication import build_plan
from app.modules.listing_rule_config.evaluation_rules import (
    EffectiveDay,
    FinancialInput,
    LifecycleInput,
    Rules,
    calculate_turnover,
    calendar_days,
    evaluate_grade,
    evaluate_stage,
    trend_stage,
)
from app.modules.listing_rule_config.lifecycle_history import stockout_recovery_days
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CUTOFF = date(2026, 12, 10)
ZERO = Decimal("0")
RULES = Rules()


def day(offset, qty=0, stock=None, source="observed"):
    d = CUTOFF - timedelta(days=offset)
    return EffectiveDay(d, stock, stock, None if qty is None else Decimal(qty), source)


def listing(stage=None, grade=None):
    return SimpleNamespace(
        id=uuid4(),
        source_account_ref="fixture",
        store_id="s",
        item_id="i",
        msku="sku",
        lifecycle_status=stage,
        product_grade=grade,
    )


def test_calendar_start_and_repair_without_sales_rows():
    assert calendar_days(date(2026, 11, 1), cutoff=CUTOFF) == 40
    early = evaluate_stage(
        LifecycleInput("启动期", startup_start=CUTOFF - timedelta(days=28)),
        (),
        cutoff=CUTOFF,
        rules=RULES,
    )
    assert early.stage == "启动期" and early.ready
    mature = evaluate_stage(
        LifecycleInput("启动期", startup_start=CUTOFF - timedelta(days=29)),
        tuple(day(i) for i in range(14)),
        cutoff=CUTOFF,
        rules=RULES,
    )
    assert mature.stage == "滞销期"
    repair = evaluate_stage(
        LifecycleInput("修复期", repair_start=CUTOFF - timedelta(days=14)),
        tuple(day(i) for i in range(14)),
        cutoff=CUTOFF,
        rules=RULES,
    )
    assert repair.stage == "滞销期"


def test_turnover_fixed_denominators_and_unknown():
    days = tuple(day(i, 2 if i in {1, 8} else 0) for i in range(14))
    result = calculate_turnover(days, cutoff=CUTOFF, rules=RULES)
    assert result.short_qty == 2 and result.medium_qty == 4
    assert result.weighted_daily == Decimal(2) / 7 and result.low
    missing = calculate_turnover(days[:-1], cutoff=CUTOFF, rules=RULES)
    assert missing.weighted_daily is None and missing.low is None


def test_trend_ignores_stock_and_uses_28_calendar_days():
    days = tuple(day(i, 6) for i in range(28))
    assert trend_stage(days, cutoff=CUTOFF, rules=RULES) == "稳定期"
    assert trend_stage(days[:-1], cutoff=CUTOFF, rules=RULES) is None


def test_stockout_does_not_require_sales_or_profit():
    days = tuple(day(i, None, ZERO) for i in range(7))
    prior = LifecycleInput("稳定期", prior_wfs_verified=True)
    assert evaluate_stage(prior, days, cutoff=CUTOFF, rules=RULES).stage == "断货期"
    no_prior = LifecycleInput(None)
    assert evaluate_stage(no_prior, days, cutoff=CUTOFF, rules=RULES).stage != "断货期"


def test_exact_25_day_long_recovery():
    values = [SimpleNamespace(day=CUTOFF - timedelta(days=i), wfs_qty=ZERO) for i in range(1, 26)]
    values.append(SimpleNamespace(day=CUTOFF, wfs_qty=Decimal(10)))
    assert (
        stockout_recovery_days(
            values,
            cutoff=CUTOFF,
            entered_at=CUTOFF - timedelta(days=19),
            rule=ListingGradeRuleConfig().inventory_repair,
        )
        == 25
    )
    decision = evaluate_stage(
        LifecycleInput("断货期", stockout_previous_stage="稳定期", stockout_recovery_days=25),
        (day(0, None, Decimal(10)),),
        cutoff=CUTOFF,
        rules=RULES,
    )
    assert decision.stage == "修复期"


def test_archive_authority_corrects_actual_stage_and_clears_grade():
    result = evaluate_rows(
        listing=listing(None, "B"),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
        history=HistoryEvidence(archived=True),
    )
    plan = build_plan(result)
    assert result.current_stage is None
    assert plan.stage == "已归档" and plan.change_stage and plan.grade_action == "clear"


def test_first_sellable_date_initializes_missing_stage_without_sales():
    result = evaluate_rows(
        listing=listing(),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
        history=HistoryEvidence(first_positive_date=CUTOFF - timedelta(days=4)),
    )
    assert result.startup_valid_days == 5
    assert build_plan(result).stage == "启动期"


def test_first_wfs_date_enables_sparse_zero_policy():
    args = dict(
        listing=listing("稳定期"),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
    )
    unknown = evaluate_rows(**args, history=HistoryEvidence())
    assert unknown.stage_candidate.turnover.weighted_daily is None
    assert unknown.grade_candidate.action == "pending"
    anchored = evaluate_rows(
        **args, history=HistoryEvidence(first_positive_date=CUTOFF - timedelta(days=13))
    )
    assert anchored.stage_candidate.turnover.weighted_daily == ZERO
    assert anchored.stage_candidate.stage == "滞销期"
    assert anchored.grade_candidate.grade == "E"
    assert "ASSUMED_ZERO_SALES:" + CUTOFF.isoformat() in anchored.notes


def test_grade_uses_configured_minimum_without_extending_calendar():
    rows = [
        FinancialInput(CUTOFF - timedelta(days=i), Decimal(10), Decimal(2), True) for i in range(14)
    ]
    assert evaluate_grade("稳定期", rows, cutoff=CUTOFF, rules=RULES).grade == "A"
    assert evaluate_grade("稳定期", rows[:-1], cutoff=CUTOFF, rules=RULES).grade == "A"
    assert evaluate_grade("稳定期", rows[:7], cutoff=CUTOFF, rules=RULES).action == "pending"


def test_retired_valid_day_thresholds_do_not_restrict_calendar_window():
    rules = Rules(short_days=2, medium_days=3, short_min_valid=4, medium_min_valid=8)
    values = tuple(day(i, 0) for i in range(3))
    assert calculate_turnover(values, cutoff=CUTOFF, rules=rules).weighted_daily == ZERO


def test_existing_monitor_repair_is_independent_of_sales_and_inventory():
    cause = ("strike_price_abnormal",)
    result = evaluate_stage(
        LifecycleInput("稳定期", monitor_causes_now=cause), (), cutoff=CUTOFF, rules=RULES
    )
    assert result.stage == "修复期" and result.repair_causes == cause


def test_monitor_recovery_still_requires_existing_normal_streak():
    cause = ("buybox_abnormal",)
    ctx = LifecycleInput(
        "修复期",
        repair_start=CUTOFF - timedelta(days=14),
        monitor_repair_causes=cause,
        monitor_recovery_pending=cause,
    )
    result = evaluate_stage(ctx, tuple(day(i) for i in range(14)), cutoff=CUTOFF, rules=RULES)
    assert result.stage == "修复期" and result.reason == "MONITOR_RECOVERY_NOT_VERIFIED"
    ctx = LifecycleInput(
        "修复期", repair_start=CUTOFF - timedelta(days=14), monitor_repair_causes=cause
    )
    result = evaluate_stage(ctx, tuple(day(i) for i in range(14)), cutoff=CUTOFF, rules=RULES)
    assert result.stage == "滞销期"


def test_monitor_observation_adapter_uses_original_threshold_and_recovery():
    config = ListingGradeRuleConfig()
    threshold = config.inventory_repair.strike_price_abnormal_days
    args = dict(
        listing=listing("稳定期"),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=config,
        rule_version=0,
        history=HistoryEvidence(),
    )
    at_threshold = {CUTOFF - timedelta(days=i): (True, None) for i in range(threshold)}
    assert (
        evaluate_rows(**args, monitor_observations=at_threshold).stage_candidate.stage == "稳定期"
    )
    beyond = {CUTOFF - timedelta(days=i): (True, None) for i in range(threshold + 1)}
    assert evaluate_rows(**args, monitor_observations=beyond).stage_candidate.stage == "修复期"

    repair_start = CUTOFF - timedelta(days=14)
    args.update(
        listing=listing("修复期"),
        history=HistoryEvidence(
            first_positive_date=CUTOFF - timedelta(days=40),
            repair_entered_at=repair_start,
            repair_reasons=("strike_price_abnormal",),
        ),
    )
    normal = config.inventory_repair.abnormal_recovery_days
    for count, expected in ((normal - 1, "修复期"), (normal, "滞销期")):
        observations = {CUTOFF - timedelta(days=i): (False, None) for i in range(count)}
        result = evaluate_rows(**args, monitor_observations=observations)
        assert result.stage_candidate.stage == expected


def test_current_testing_states_come_from_registered_business_state():
    from app.modules.listing_rule_config.new_product_workflow import (
        DecisionEvidence,
        classify_active_workflow,
    )

    evidence = DecisionEvidence(("a", "s", "i"), None, reason="NO_CONFIRMED_DECISION")
    for status in ("测评中", "待市场评分", "待等级确认", "待测评确认"):
        assert (
            classify_active_workflow(
                evidence,
                status=status,
                registered_testing=True,
                tracking_enrolled=False,
                tracking_archived=False,
            )
            == "测品期"
        )
    assert (
        classify_active_workflow(
            evidence,
            status="测评中",
            registered_testing=False,
            tracking_enrolled=False,
            tracking_archived=False,
        )
        is None
    )
    assert (
        classify_active_workflow(
            evidence,
            status="待到货",
            registered_testing=True,
            tracking_enrolled=False,
            tracking_archived=False,
        )
        == "测品期"
    )


def test_active_tracking_and_terminal_conflict_precedence():
    from app.modules.listing_rule_config.new_product_workflow import (
        DecisionEvidence,
        classify_active_workflow,
    )

    key = ("a", "s", "i")
    options = dict(status="测评通过", registered_testing=False, tracking_enrolled=True)
    evidence = DecisionEvidence(key, "testing_pass")
    assert classify_active_workflow(evidence, **options, tracking_archived=False) == "打品期"
    assert classify_active_workflow(evidence, **options, tracking_archived=True) is None
    assert (
        classify_active_workflow(
            DecisionEvidence(key, "promotion_pass"), **options, tracking_archived=False
        )
        is None
    )
    assert (
        classify_active_workflow(
            DecisionEvidence(key, None, reason="TRACKING_RESULT_CONFLICT"),
            **options,
            tracking_archived=False,
        )
        is None
    )


def test_authoritative_testing_is_not_overridden_by_sales_or_finance():
    args = dict(
        listing=listing(None),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
    )
    result = evaluate_rows(
        **args, history=HistoryEvidence(workflow_stage="测品期", workflow_status="待市场评分")
    )
    plan = build_plan(result)
    assert plan.stage == "测品期" and plan.change_stage and plan.grade is None
    assert "ACTIVE_NEW_PRODUCT_STATUS:待市场评分" in result.notes


def test_authoritative_promotion_remains_rated_and_archive_wins():
    args = dict(
        listing=listing("稳定期", "B"),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
    )
    result = evaluate_rows(**args, history=HistoryEvidence(workflow_stage="打品期"))
    plan = build_plan(result)
    assert plan.stage == "打品期" and plan.change_stage and plan.grade == "B"
    result = evaluate_rows(**args, history=HistoryEvidence(workflow_stage="打品期", archived=True))
    plan = build_plan(result)
    assert plan.stage == "已归档" and plan.grade_action == "clear"


def test_workflow_never_overwrites_manual_or_clearance_protection():
    args = dict(
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
    )
    result = evaluate_rows(
        **args,
        listing=listing("稳定期"),
        history=HistoryEvidence(workflow_stage="打品期", manual_locked=True),
    )
    assert build_plan(result).stage == "稳定期"
    result = evaluate_rows(
        **args, listing=listing("清货期"), history=HistoryEvidence(workflow_stage="打品期")
    )
    assert build_plan(result).stage == "清货期"


def test_explicitly_restored_archive_can_resume_known_startup():
    first = CUTOFF - timedelta(days=10)
    result = evaluate_rows(
        listing=listing("已归档"),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
        history=HistoryEvidence(archive_restored=True, first_positive_date=first),
    )
    assert build_plan(result).stage == "启动期"
    assert result.startup_valid_days == 11


def _calendar_zero_args(first=None):
    return dict(
        listing=listing("稳定期", "B"),
        stock_rows=[],
        sales_rows=[],
        all_stores_ad_totals={},
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
        history=HistoryEvidence(first_positive_date=first),
    )


def test_calendar_zero_does_not_invent_pre_wfs_days():
    result = evaluate_rows(**_calendar_zero_args(CUTOFF - timedelta(days=5)))
    assert result.stage_candidate.turnover.medium_valid == 6
    assert result.stage_candidate.turnover.weighted_daily is None
    assert result.grade_candidate.action == "pending"
    assert CUTOFF - timedelta(days=6) in result.missing_sales_dates


def test_calendar_zero_real_sales_win_over_sparse_default():
    args = _calendar_zero_args(CUTOFF - timedelta(days=40))
    days = [CUTOFF, CUTOFF - timedelta(days=8)]
    args["sales_rows"] = [
        SimpleNamespace(
            source_account_ref="fixture",
            store_id="s",
            item_id="i",
            msku="sku",
            business_date_la=d,
            sales_qty=Decimal(2),
            sales_amount=Decimal(10),
            gross_profit_amount=Decimal(2),
            ad_spend_amount=ZERO,
            sem_ad_spend_amount=ZERO,
            cost_status="complete",
            missing_cost_codes_json=[],
            sales_currency_code="USD",
            gross_profit_currency_code="USD",
            ad_spend_currency_code="USD",
        )
        for d in days
    ]
    args["all_stores_ad_totals"] = dict.fromkeys(days, ZERO)
    result = evaluate_rows(**args)
    turnover = result.stage_candidate.turnover
    assert turnover.weighted_daily == Decimal(2) / Decimal(7)
    assert turnover.low is True
    assert result.grade_candidate.grade == "E"
    assert not any(
        note == "ASSUMED_ZERO_SALES:" + d.isoformat() for note in result.notes for d in days
    )
    assert all(row.effective_stock is None for row in result.effective_days)


def test_upstream_sales_warning_does_not_veto_published_data_or_zero_policy():
    args = _calendar_zero_args(CUTOFF - timedelta(days=40))
    result = evaluate_rows(**args, sales_sync_failed_dates=frozenset({CUTOFF}))
    assert result.stage_candidate.turnover.weighted_daily == ZERO
    assert result.grade_candidate.grade == "E"
    assert "GRADE_DAILY_SALES_SYNC_FAILED" not in result.financial_issues
    assert CUTOFF not in result.missing_sales_dates
    assert "ASSUMED_ZERO_SALES:" + CUTOFF.isoformat() in result.notes
    assert "UPSTREAM_SALES_SYNC_WARNING:" + CUTOFF.isoformat() in result.notes


def test_upstream_finance_warning_does_not_block_sales_or_rating():
    args = _calendar_zero_args(CUTOFF - timedelta(days=40))
    result = evaluate_rows(**args, finance_sync_failed_dates=frozenset({CUTOFF}))
    assert result.stage_candidate.stage == "滞销期"
    assert result.stage_candidate.turnover.weighted_daily == ZERO
    assert result.grade_candidate.grade == "E"
    assert "ASSUMED_ZERO_FINANCIAL:" + CUTOFF.isoformat() in result.notes
    assert "UPSTREAM_FINANCE_SYNC_WARNING:" + CUTOFF.isoformat() in result.notes


def test_sync_failure_scope_and_latest_exact_success():
    from datetime import datetime, time
    from zoneinfo import ZoneInfo

    from app.modules.listing_rule_config.evaluation_engine import (
        ListingKey,
        known_sync_failure_dates,
    )

    la = ZoneInfo("America/Los_Angeles")
    stamp = datetime.combine(CUTOFF, time.min, tzinfo=la)
    prior = CUTOFF - timedelta(days=1)
    earlier = datetime.combine(prior, time.min, tzinfo=la)
    runs = (
        ("saleStatPageList", "failed", earlier, stamp, stamp, 2, 0, 2, "FAIL"),
        (
            "saleStatPageList",
            "succeeded",
            earlier,
            earlier,
            stamp + timedelta(hours=1),
            1,
            1,
            0,
            None,
        ),
        ("saleStatPageList", "failed", None, None, stamp, 3, 0, 3, "FAIL"),
    )
    anomalies = (
        ("saleStatPageList", prior, "another", "i", None, "ERR"),
        ("walmartAdItemSpList", prior, "s", "i", "sku", "ERR"),
        ("walmartAdItemSpList", CUTOFF, "s", "another", None, "ERR"),
    )
    sales, finance = known_sync_failure_dates(
        ListingKey("fixture", "s", "i", "sku"), (runs, anomalies), start=prior, cutoff=CUTOFF
    )
    assert sales == frozenset({CUTOFF})
    assert finance == frozenset({prior, CUTOFF})


def test_sync_failure_cache_rechecks_before_commit():
    from unittest.mock import Mock

    import pytest

    from app.modules.listing_rule_config.evaluation_engine import WindowTotalsCache

    cache = WindowTotalsCache()
    load = Mock(
        side_effect=[((), ()), ((), (("saleStatPageList", CUTOFF, None, None, None, "ERR"),))]
    )
    cache.read_sync_failures("fixture", CUTOFF, CUTOFF, load)
    cache.read_sync_failures("fixture", CUTOFF, CUTOFF, load)
    assert load.call_count == 1
    with pytest.raises(RuntimeError, match="LISTING_SYNC_FAILURE_EVIDENCE_CHANGED"):
        cache.assert_unchanged(lambda *_: {})


def test_cd_followup_requires_real_publication_and_preserves_original_date():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from app.modules.listing_rule_config.batch import ensure_published_followup

    snap = SimpleNamespace(
        id=uuid4(),
        listing_id=uuid4(),
        source_account_ref="fixture",
        store_id="s",
        item_id="i",
        msku="sku",
        cutoff_date_la=CUTOFF,
        grade_candidate="D",
        published=True,
        publication_status="v3_applied",
        evidence_json=[],
    )
    session = Mock()
    due = CUTOFF + timedelta(days=2)
    assert not ensure_published_followup(session, snap, "owner", due)
    session.add.assert_not_called()
    snap.evidence_json = ["V3_APPLIED_GRADE_ACTION:publish"]
    session.scalar.return_value = None
    assert ensure_published_followup(session, snap, "owner", due)
    task = session.add.call_args.args[0]
    assert (task.snapshot_id, task.grade, task.due_date_cn, task.status) == (
        snap.id,
        "D",
        due,
        "pending",
    )
    session.commit.assert_not_called()
    session.scalar.return_value = uuid4()
    assert not ensure_published_followup(session, snap, "owner", due)
    assert session.add.call_count == 1


def test_cd_recovery_uses_run_date_and_never_commits_caller_transaction():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from app.modules.listing_rule_config.batch import ListingEvaluationBatchService

    run_id = uuid4()
    due = CUTOFF + timedelta(days=2)
    run = SimpleNamespace(
        status="partial", cutoff_date_la=CUTOFF, rule_version=2, schedule_date_cn=due
    )
    snap = SimpleNamespace(
        id=uuid4(),
        listing_id=uuid4(),
        source_account_ref="fixture",
        store_id="s",
        item_id="i",
        msku="sku",
        cutoff_date_la=CUTOFF,
        grade_candidate="C",
        published=True,
        publication_status="published",
    )
    session = Mock()
    session.get.return_value = run
    session.execute.return_value.all.return_value = [(snap, "owner")]
    session.scalar.return_value = None
    assert (
        ListingEvaluationBatchService(session).create_followups_for_published_run(
            run_id=run_id, commit=False
        )
        == 1
    )
    assert session.add.call_args.args[0].due_date_cn == due
    session.flush.assert_called_once()
    session.commit.assert_not_called()
    run.status = "running"
    assert (
        ListingEvaluationBatchService(session).create_followups_for_published_run(
            run_id=run_id, commit=False
        )
        == 0
    )


def test_retired_celery_entrypoints_never_publish():
    import pytest

    from app.modules.listing_rule_config import tasks

    assert tasks.scheduler_tick.run() is None
    assert tasks.lifecycle_scheduler_tick.run() is None
    with pytest.raises(RuntimeError, match="LISTING_LEGACY_PUBLICATION_RETIRED"):
        tasks.publish_grade_run.run("not-a-real-run")


def test_batch_snapshot_coverage_requires_audit_for_every_omission():
    import pytest

    from app.modules.listing_rule_config.evaluation_cycle import validate_batch_snapshot_coverage

    first, second = uuid4(), uuid4()
    validate_batch_snapshot_coverage((first, second), [first, second], [])
    with pytest.raises(RuntimeError, match="SNAPSHOT_COVERAGE_INVALID"):
        validate_batch_snapshot_coverage((first, second), [first], [])
    with pytest.raises(RuntimeError, match="SNAPSHOT_SCOPE_INVALID"):
        validate_batch_snapshot_coverage((first, second), [first, first], [])
    with pytest.raises(RuntimeError, match="SNAPSHOT_SCOPE_INVALID"):
        validate_batch_snapshot_coverage((first, second), [first, uuid4()], [])
    failure = {"listing_id": str(second), "snapshot_error_code": "LISTING_ITEM_EXECUTION_FAILED"}
    validate_batch_snapshot_coverage((first, second), [first], [failure])
    with pytest.raises(RuntimeError, match="SNAPSHOT_COVERAGE_INVALID"):
        validate_batch_snapshot_coverage((first, second), [first, second], [failure])


def test_sparse_zero_keeps_ad_only_loss_and_fixed_calendar_denominator():
    args = _calendar_zero_args(CUTOFF - timedelta(days=40))
    args["sales_rows"] = [
        SimpleNamespace(
            source_account_ref="fixture",
            store_id="s",
            item_id="i",
            msku="sku",
            business_date_la=CUTOFF,
            sales_qty=ZERO,
            sales_amount=ZERO,
            gross_profit_amount=Decimal("-3"),
            ad_spend_amount=Decimal("3"),
            sem_ad_spend_amount=ZERO,
            cost_status="complete",
            missing_cost_codes_json=[],
            sales_currency_code="USD",
            gross_profit_currency_code="USD",
            ad_spend_currency_code="USD",
        )
    ]
    args["all_stores_ad_totals"] = {CUTOFF: Decimal("3")}
    result = evaluate_rows(**args)
    assert result.stage_candidate.stage == "滞销期"
    assert result.stage_candidate.turnover.weighted_daily == ZERO
    assert result.grade_candidate.grade == "D"
    assert result.grade_candidate.short_profit == Decimal("-3")
    assert result.grade_candidate.medium_profit == Decimal("-3")
    assert "ASSUMED_ZERO_FINANCIAL:" + CUTOFF.isoformat() not in result.notes


def test_sparse_zero_never_masks_invalid_existing_financial_row():
    args = _calendar_zero_args(CUTOFF - timedelta(days=40))
    args["sales_rows"] = [
        SimpleNamespace(
            source_account_ref="fixture",
            store_id="s",
            item_id="i",
            msku="sku",
            business_date_la=CUTOFF,
            sales_qty=ZERO,
            sales_amount=ZERO,
            gross_profit_amount=Decimal("-3"),
            ad_spend_amount=Decimal("3"),
            sem_ad_spend_amount=ZERO,
            cost_status="missing",
            missing_cost_codes_json=["cost"],
            sales_currency_code="USD",
            gross_profit_currency_code="USD",
            ad_spend_currency_code="USD",
        )
    ]
    args["all_stores_ad_totals"] = {CUTOFF: Decimal("3")}
    result = evaluate_rows(**args)
    assert result.stage_candidate.turnover.weighted_daily == ZERO
    assert result.grade_candidate.action == "pending"
    assert "GRADE_COST_INCOMPLETE" in result.financial_issues
    assert "ASSUMED_ZERO_FINANCIAL:" + CUTOFF.isoformat() not in result.notes
