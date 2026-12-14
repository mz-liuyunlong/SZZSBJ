from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.modules.listing_rule_config.historical_recovery import (
    MARKER,
    historical_repair_start,
    historical_success_may_operate,
    recent_long_recovery,
    recovery_date_from_reason,
)

START = date(2026, 10, 1)


def series(values):
    return [
        SimpleNamespace(
            day=START + timedelta(days=i),
            source="observed" if q is not None else "unknown",
            observed_stock=Decimal(q) if q is not None else None,
            effective_stock=Decimal(q) if q is not None else None,
        )
        for i, q in enumerate(values)
    ]


def detect(rows, first=START):
    return recent_long_recovery(
        rows, first_positive=first, cutoff=rows[-1].day, low=5, long_days=25, repair_days=15
    )


def test_exact_25_day_episode_and_actual_recovery_date():
    rows = series([10] + [0] * 25 + [20] * 3)
    result = detect(rows)
    assert result.low_days == 25 and result.recovery_date == START + timedelta(days=26)


def test_24_days_not_long():
    assert detect(series([10] + [0] * 24 + [20])) is None


def test_old_recovery_not_reopened():
    assert detect(series([10] + [0] * 25 + [20] * 15)) is None


def test_day_14_still_repair():
    assert detect(series([10] + [0] * 25 + [20] * 14)) is not None


def test_unknown_gap_breaks_run_and_no_unobserved_recovery():
    assert detect(series([10] + [0] * 13 + [None] + [0] * 13 + [20])) is None
    assert detect(series([10] + [0] * 25 + [None])) is None


def test_prior_stock_date_required():
    assert detect(series([0] * 25 + [20]), first=None) is None
    rows = series([0] * 25 + [20])
    assert detect(rows, first=rows[-1].day) is None


def test_approved_bounded_gap_and_short_interruption_retains_long_recovery():
    rows = series([10] + [0] * 25 + [20, 20, 0, 20])
    rows[8].source = "bounded_low_gap"
    rows[8].observed_stock = None
    result = detect(rows)
    assert result.low_days == 25 and result.recovery_date == START + timedelta(days=26)


def test_preserve_startup_owner_policy_and_protected_stages():
    result = detect(series([10] + [0] * 25 + [20]))
    args = dict(
        recovery=result,
        first_positive=START,
        cutoff=result.recovery_date,
        startup_days=30,
        startup_policy=None,
    )
    assert historical_repair_start(current_stage="启动期", **args) is None
    args["startup_policy"] = "repair"
    assert historical_repair_start(current_stage="启动期", **args) == result.recovery_date
    for stage in ("测品期", "打品期", "清货期", "已归档", "修复期", "断货期"):
        assert historical_repair_start(current_stage=stage, **args) is None
    args.update(first_positive=START - timedelta(days=60), startup_policy=None)
    assert historical_repair_start(current_stage=None, **args) == result.recovery_date


def test_history_marker_preserves_original_clock():
    end = START + timedelta(days=10)
    assert (
        recovery_date_from_reason(
            "V3:HISTORICAL_LONG_STOCKOUT_RECOVERY;断货;" + MARKER + START.isoformat(), end
        )
        == START
    )
    assert recovery_date_from_reason("V3:OLD;" + MARKER + "bad", end) == end
    assert recovery_date_from_reason("V3:OLD", end) == end


def test_only_unambiguous_success_projection_may_operate():
    d = SimpleNamespace(
        event=None,
        active_stage=None,
        reason="TRACKING_TRANSITION_UNVERIFIED",
        historical_success_projection=True,
    )
    assert historical_success_may_operate(d, current_stage=None, first_stock_mature=True)
    assert not historical_success_may_operate(d, current_stage=None, first_stock_mature=False)
    assert not historical_success_may_operate(d, current_stage="测品期", first_stock_mature=True)
    d.historical_success_projection = False
    assert not historical_success_may_operate(d, current_stage="稳定期", first_stock_mature=True)
    d.historical_success_projection = True
    d.reason = "SKU_DECISION_EVIDENCE_PENDING"
    assert not historical_success_may_operate(d, current_stage="稳定期", first_stock_mature=True)
