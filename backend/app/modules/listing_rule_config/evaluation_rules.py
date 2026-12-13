"""V3 Listing decision kernel (local review slice, not registered for publication).

Every input is already scoped to a single source account/store/Item and LA day.
This module has no ORM, I/O, task dispatch, approval mutation or provider calls.
Inferred stock is evidence for review, never a replacement for the inventory fact.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Literal

ZERO = Decimal("0")
NORMAL = frozenset({"上升期", "稳定期", "下滑期", "滞销期"})
RATED = frozenset({"打品期", "启动期", "上升期", "稳定期", "下滑期", "滞销期", "修复期"})
PROTECTED = frozenset({"测品期", "打品期", "清货期", "已归档"})
ALL_STAGES = RATED | PROTECTED | {"断货期"}


class MixedProfitPolicy(StrEnum):
    # Keep the legacy Enum text/format behavior.
    __str__ = Enum.__str__
    __format__ = Enum.__format__
    ANY_LOSS = "any_loss"
    WEIGHTED_AMOUNT = "weighted_amount"


@dataclass(frozen=True)
class Rules:
    short_days: int = 7
    medium_days: int = 14
    short_weight: int = 60
    medium_weight: int = 40
    short_min_valid: int = 4
    medium_min_valid: int = 8
    low_turnover: Decimal = Decimal("0.3")
    low_stock: int = 5
    startup_days: int = 30
    stockout_days: int = 7
    long_stockout_days: int = 25
    repair_days: int = 15
    min_week_valid: int = 4
    growth_min_valid_30: int = 14
    decline_min_valid_30: int = 21
    stable_min_valid_30: int = 21
    growth_tiers: tuple[int, ...] = (50, 40, 30, 25, 20)
    decline_tiers: tuple[int, ...] = (50, 40, 30, 25, 20)
    a_above: Decimal = Decimal("15")
    b_min: Decimal = Decimal("10")
    c_min: Decimal = Decimal("5")
    # None is intentionally unresolved. Preview can estimate, but publication
    # integration must not approve inferred evidence without an owner policy.
    max_inferred_days: int | None = None
    startup_long_stockout: Literal["resume_startup", "repair"] | None = None
    mixed_profit: MixedProfitPolicy | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.short_days < self.medium_days <= 180:
            raise ValueError("invalid rating windows")
        if (
            self.short_weight + self.medium_weight != 100
            or min(self.short_weight, self.medium_weight) <= 0
        ):
            raise ValueError("invalid weights")
        if not self.low_turnover.is_finite() or self.low_turnover <= ZERO:
            raise ValueError("low-turnover threshold must be positive")
        if self.low_stock < 0 or self.startup_days < 1 or self.repair_days < 1:
            raise ValueError("invalid inventory or observation thresholds")
        if not 1 <= self.stockout_days < self.long_stockout_days:
            raise ValueError("invalid stockout duration thresholds")
        for tiers in (self.growth_tiers, self.decline_tiers):
            if (
                len(tiers) != 5
                or any(x <= 0 for x in tiers)
                or any(a < b for a, b in zip(tiers, tiers[1:], strict=False))
            ):
                raise ValueError("invalid sales tiers")
        if not self.c_min < self.b_min < self.a_above:
            raise ValueError("invalid margin thresholds")
        if self.max_inferred_days is not None and self.max_inferred_days < 0:
            raise ValueError("invalid inference horizon")
        if self.startup_long_stockout not in {None, "resume_startup", "repair"}:
            raise ValueError("invalid startup recovery policy")

    @classmethod
    def from_existing(cls, config, **new_options) -> Rules:
        """Adapt current ListingGradeRuleConfig, without adding another rule store."""
        life = config.lifecycle
        inv = config.inventory_repair
        names = ("lt2", "from2to5", "from5to10", "from10to20", "gte20")
        return cls(
            short_days=config.short_days,
            medium_days=config.medium_days,
            short_weight=config.short_weight_percent,
            medium_weight=config.medium_weight_percent,
            short_min_valid=config.short_min_valid_days,
            medium_min_valid=config.medium_min_valid_days,
            low_stock=inv.low_stock_max_units,
            stockout_days=inv.stockout_consecutive_days,
            long_stockout_days=inv.long_stockout_days,
            repair_days=inv.stockout_repair_valid_days,
            growth_tiers=tuple(getattr(life.growth_threshold_pct, key) for key in names),
            decline_tiers=tuple(getattr(life.decline_threshold_pct, key) for key in names),
            a_above=config.a_above_percent,
            b_min=config.b_min_percent,
            c_min=config.c_min_percent,
            **new_options,
        )


def _quantity(value: Decimal | None) -> bool:
    return value is not None and value.is_finite() and value >= ZERO


@dataclass(frozen=True)
class DayInput:
    day: date
    observed_stock: Decimal | None
    # Only confirmed WFS quantities; missing is not zero and FBM is excluded.
    sales_qty: Decimal | None
    # Optional confirmed signed net changes other than sales, e.g. receipt.
    inventory_delta: Decimal = ZERO


@dataclass(frozen=True)
class EffectiveDay:
    day: date
    observed_stock: Decimal | None
    effective_stock: Decimal | None
    sales_qty: Decimal | None
    source: Literal["observed", "inferred", "unknown", "conflict", "bounded_low_gap"]
    anchor_day: date | None = None
    inferred_days: int = 0
    note: str = ""


def resolve_inventory(
    rows: list[DayInput],
    *,
    cutoff: date,
    rules: Rules,
    allow_sales_inference: bool = True,
) -> tuple[EffectiveDay, ...]:
    """Roll missing days forward using confirmed same-scope WFS sales.

    A real snapshot wins and is never debited twice. Unknown sales or a
    contradiction breaks the inference chain until a new real anchor appears.
    Missing calendar rows are made explicit. Future observations are ignored.
    """
    by_day = {}
    for row in rows:
        if row.day > cutoff:
            continue
        if row.day in by_day:
            raise ValueError(f"duplicate inventory day {row.day}")
        by_day[row.day] = row
    if not by_day:
        return ()
    result = []
    previous = None
    anchor = None
    cursor = min(by_day)
    while cursor <= cutoff:
        row = by_day.get(cursor, DayInput(cursor, None, None))
        sales = row.sales_qty if _quantity(row.sales_qty) else None
        stock = row.observed_stock
        age = (cursor - anchor).days if anchor is not None else 0
        if _quantity(stock):
            anchor = cursor
            item = EffectiveDay(cursor, stock, stock, sales, "observed", anchor)
        elif stock is not None:
            item = EffectiveDay(
                cursor, stock, None, sales, "conflict", anchor, age, "INVALID_REAL_STOCK"
            )
        elif not allow_sales_inference:
            item = EffectiveDay(
                cursor,
                None,
                None,
                sales,
                "unknown",
                anchor,
                age,
                "WFS_ONLY_SALES_NOT_VERIFIED",
            )
        elif previous is None or previous.effective_stock is None or sales is None:
            item = EffectiveDay(
                cursor, None, None, sales, "unknown", anchor, age, "MISSING_ANCHOR_OR_SALES"
            )
        elif rules.max_inferred_days is not None and age > rules.max_inferred_days:
            item = EffectiveDay(
                cursor, None, None, sales, "unknown", anchor, age, "INFERENCE_LIMIT"
            )
        elif not row.inventory_delta.is_finite():
            item = EffectiveDay(cursor, None, None, sales, "conflict", anchor, age, "INVALID_DELTA")
        else:
            raw = previous.effective_stock + row.inventory_delta - sales
            if raw < ZERO:
                # A zero-clamped display estimate would hide evidence of an
                # unobserved receipt/adjustment. Do not use it for a transition.
                item = EffectiveDay(
                    cursor,
                    None,
                    None,
                    sales,
                    "conflict",
                    anchor,
                    age,
                    "SALES_EXCEED_ESTIMATED_STOCK",
                )
            else:
                item = EffectiveDay(
                    cursor, None, raw, sales, "inferred", anchor, age, "PREVIOUS_MINUS_WFS_SALES"
                )
        result.append(item)
        previous = item
        cursor += timedelta(days=1)
    return tuple(result)


def _window_sales(days: tuple[EffectiveDay, ...], *, cutoff: date, length: int):
    """A fixed calendar window. Missing/ambiguous data is not a zero sale."""
    start = cutoff - timedelta(days=length - 1)
    by_day = {}
    seen = set()
    for row in days:
        if not start <= row.day <= cutoff:
            continue
        if row.day in seen:
            raise ValueError("DUPLICATE_SALES_DATE")
        seen.add(row.day)
        if _quantity(row.sales_qty):
            by_day[row.day] = row.sales_qty
    return by_day


@dataclass(frozen=True)
class Turnover:
    short_valid: int
    medium_valid: int
    short_qty: Decimal
    medium_qty: Decimal
    weighted_daily: Decimal | None
    low: bool | None


def calculate_turnover(days: tuple[EffectiveDay, ...], *, cutoff: date, rules: Rules) -> Turnover:
    """Only confirmed values, divided by fixed calendar window lengths."""
    medium = _window_sales(days, cutoff=cutoff, length=rules.medium_days)
    short_start = cutoff - timedelta(days=rules.short_days - 1)
    short = {day: qty for day, qty in medium.items() if day >= short_start}
    s = sum(short.values(), ZERO)
    m = sum(medium.values(), ZERO)
    weighted = low = None
    # Coverage is independent of duration. No minimum number of active days.
    if len(short) == rules.short_days and len(medium) == rules.medium_days:
        numerator = (
            s * rules.medium_days * rules.short_weight + m * rules.short_days * rules.medium_weight
        )
        denominator = Decimal(rules.short_days * rules.medium_days * 100)
        weighted = numerator / denominator
        low = numerator < rules.low_turnover * denominator
    return Turnover(len(short), len(medium), s, m, weighted, low)


def _tier(avg: Decimal, tiers: tuple[int, ...]) -> int:
    return tiers[next((i for i, boundary in enumerate((2, 5, 10, 20)) if avg < boundary), 4)]


def trend_stage(days: tuple[EffectiveDay, ...], *, cutoff: date, rules: Rules) -> str | None:
    """Four fixed seven-calendar-day windows; retain existing tier thresholds."""
    by_day = _window_sales(days, cutoff=cutoff, length=28)
    if len(by_day) != 28:
        return None
    weeks = []
    for i in range(4):
        start = cutoff - timedelta(days=27 - i * 7)
        weeks.append(sum((by_day[start + timedelta(days=j)] for j in range(7)), ZERO))
    means = [total / 7 for total in weeks]
    a = (weeks[0] + weeks[1]) / 14
    b = (weeks[2] + weeks[3]) / 14
    if (
        a > ZERO
        and means[1] > means[2] > means[3]
        and (a - b) * 100 / a >= _tier(a, rules.decline_tiers)
    ):
        return "下滑期"
    if (
        a > ZERO
        and means[1] < means[2] < means[3]
        and (b - a) * 100 / a >= _tier(a, rules.growth_tiers)
    ):
        return "上升期"
    return "稳定期"


@dataclass(frozen=True)
class LifecycleInput:
    current_stage: str | None
    # Historical mature status must be proven, not inferred from a missing date.
    mature_verified: bool = False
    prior_wfs_verified: bool = False
    # Verified receipt after latest successful promotion decision. Old stock or
    # a guessed increase is not a receipt. For non-promotion listings, caller
    # supplies the verified first formal operating date instead.
    startup_start: date | None = None
    startup_valid_days: int | None = None
    repair_start: date | None = None
    repair_valid_days: int | None = None
    stockout_previous_stage: str | None = None
    stockout_recovery_days: int | None = None
    unaccepted_long_stockout: bool = False
    manual_locked: bool = False
    monitor_causes_now: tuple[str, ...] = ()
    monitor_repair_causes: tuple[str, ...] = ()
    monitor_recovery_pending: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageDecision:
    stage: str | None
    reason: str
    ready: bool
    turnover: Turnover
    low_streak: int = 0
    stockout_start: date | None = None
    inferred_evidence: bool = False
    owner_policy_pending: bool = False
    repair_causes: tuple[str, ...] = ()


def calendar_days(start: date | None, *, cutoff: date) -> int | None:
    """Inclusive LA calendar dates; launch date is day one."""
    if start is None or start > cutoff:
        return None
    return (cutoff - start).days + 1


def evaluate_stage(
    ctx: LifecycleInput, days: tuple[EffectiveDay, ...], *, cutoff: date, rules: Rules
) -> StageDecision:
    turn = calculate_turnover(days, cutoff=cutoff, rules=rules)
    by_day = {r.day: r for r in days if r.day <= cutoff}
    today = by_day.get(cutoff)
    streak = 0
    cursor = cutoff
    inferred = False

    def stock(row):
        if row is None:
            return None
        if row.source == "inferred" and rules.max_inferred_days is None:
            return None
        return row.effective_stock

    while cursor in by_day:
        if ctx.startup_start is not None and cursor < ctx.startup_start:
            break
        row = by_day[cursor]
        qty = stock(row)
        if qty is None or qty > rules.low_stock:
            break
        inferred = inferred or row.source == "inferred"
        streak += 1
        cursor -= timedelta(days=1)

    def answer(stage, reason, ready=True, pending=False, used_inferred=False, causes=()):
        return StageDecision(
            stage,
            reason,
            ready and not used_inferred,
            turn,
            streak,
            cursor + timedelta(days=1) if streak else None,
            used_inferred,
            pending,
            tuple(causes),
        )

    current = ctx.current_stage
    if current is not None and current not in ALL_STAGES:
        return answer(current, "UNKNOWN_STAGE", False)
    if current in PROTECTED or ctx.manual_locked:
        return answer(current, "WORKFLOW_OR_MANUAL_PROTECTED")
    if current == "启动期" and calendar_days(ctx.startup_start, cutoff=cutoff) is None:
        return answer(current, "WAITING_FOR_FIRST_WFS_SELLABLE_DATE", False)
    if ctx.prior_wfs_verified and streak >= rules.stockout_days:
        return answer("断货期", "LOW_STOCK_DURATION_MET", used_inferred=inferred)
    if current == "断货期":
        qty = stock(today)
        if qty is None or qty <= rules.low_stock:
            return answer(current, "STOCKOUT_RECOVERY_NOT_VERIFIED", False)
        long = ctx.unaccepted_long_stockout or (
            ctx.stockout_recovery_days is not None
            and ctx.stockout_recovery_days >= rules.long_stockout_days
        )
        if not long and (
            ctx.stockout_recovery_days is None or ctx.stockout_recovery_days < rules.stockout_days
        ):
            return answer(current, "STOCKOUT_RECOVERY_DURATION_UNKNOWN", False)
        if ctx.stockout_previous_stage == "启动期" and long:
            if rules.startup_long_stockout is None:
                return answer(current, "STARTUP_LONG_STOCKOUT_POLICY_PENDING", False, True)
            target = "启动期" if rules.startup_long_stockout == "resume_startup" else "修复期"
        elif long:
            target = "修复期"
        elif ctx.stockout_previous_stage in NORMAL | {"启动期", "修复期"}:
            target = ctx.stockout_previous_stage
        else:
            return answer(current, "PRE_STOCKOUT_STAGE_UNKNOWN", False)
        return answer(
            target,
            "LONG_STOCKOUT_RECOVERY" if long else "SHORT_STOCKOUT_RECOVERY",
            used_inferred=today is not None and today.source == "inferred",
            causes=tuple(
                dict.fromkeys(
                    (
                        *(("stockout",) if long and target == "修复期" else ()),
                        *ctx.monitor_repair_causes,
                        *ctx.monitor_causes_now,
                    )
                )
            )
            if target == "修复期"
            else (),
        )
    if (
        current != "修复期"
        and ctx.monitor_causes_now
        and (current in NORMAL | {"启动期"} or (current is None and ctx.prior_wfs_verified))
    ):
        return answer("修复期", "MONITOR_ABNORMAL_DURATION_MET", causes=ctx.monitor_causes_now)
    if current == "启动期" or (current is None and not ctx.mature_verified):
        elapsed = calendar_days(ctx.startup_start, cutoff=cutoff)
        if elapsed is None:
            return answer(current, "WAITING_FOR_FIRST_WFS_SELLABLE_DATE", False)
        if elapsed < rules.startup_days:
            return answer("启动期", "STARTUP_OBSERVATION_INCOMPLETE")
    elif current == "修复期":
        elapsed = calendar_days(ctx.repair_start, cutoff=cutoff)
        if elapsed is None:
            return answer(current, "REPAIR_COUNT_UNKNOWN", False)
        if elapsed < rules.repair_days:
            return answer(
                current, "REPAIR_OBSERVATION_INCOMPLETE", causes=ctx.monitor_repair_causes
            )
        if ctx.monitor_recovery_pending:
            return answer(
                current, "MONITOR_RECOVERY_NOT_VERIFIED", False, causes=ctx.monitor_repair_causes
            )
    # Operating performance is independent of missing historical inventory.
    # A true unknown sales window still cannot be fabricated as normal or zero.
    if turn.low is None:
        return answer(current, "TURNOVER_COVERAGE_INSUFFICIENT", False)
    if turn.low:
        return answer("滞销期", "WEIGHTED_DAILY_SALES_BELOW_THRESHOLD")
    stage = trend_stage(days, cutoff=cutoff, rules=rules)
    if stage is None:
        return answer(current, "TREND_COVERAGE_INSUFFICIENT", False)
    return answer(stage, "GROWTH_DECLINE_OR_STABLE_FALLBACK")


@dataclass(frozen=True)
class FinancialInput:
    day: date
    sales: Decimal | None
    profit: Decimal | None
    # Validated by the existing Daily Sales reader, not invented here.
    verified: bool


@dataclass(frozen=True)
class GradeDecision:
    grade: str | None
    action: Literal["publish", "clear", "pending"]
    reason: str
    short_profit: Decimal | None = None
    medium_profit: Decimal | None = None
    weighted_margin: Decimal | None = None
    short_valid: int = 0
    medium_valid: int = 0


def evaluate_grade(
    stage: str | None,
    rows: list[FinancialInput],
    *,
    cutoff: date,
    rules: Rules,
    turnover: Turnover | None = None,
) -> GradeDecision:
    if stage is None or stage not in ALL_STAGES:
        return GradeDecision(None, "pending", "LIFECYCLE_UNKNOWN")
    if stage not in RATED:
        return GradeDecision(None, "clear", "STAGE_NOT_RATED")
    start = cutoff - timedelta(days=rules.medium_days - 1)
    scoped = [r for r in rows if start <= r.day <= cutoff]
    if len({r.day for r in scoped}) != len(scoped):
        return GradeDecision(None, "pending", "DUPLICATE_FINANCIAL_DATE")
    valid = [
        r
        for r in scoped
        if r.verified and _quantity(r.sales) and r.profit is not None and r.profit.is_finite()
    ]
    short = [r for r in valid if r.day >= cutoff - timedelta(days=rules.short_days - 1)]
    # Calendar windows stay fixed. Valid zero days count; unknown days do not.
    # Historical configurations can carry minima larger than a shortened window.
    # Cap those legacy values to the window instead of making rating impossible.
    if (
        len(short) < min(rules.short_days, rules.short_min_valid)
        or len(valid) < min(rules.medium_days, rules.medium_min_valid)
    ):
        return GradeDecision(
            None,
            "pending",
            "FINANCIAL_COVERAGE_INSUFFICIENT",
            short_valid=len(short),
            medium_valid=len(valid),
        )
    sp = sum((r.profit for r in short), ZERO)
    mp = sum((r.profit for r in valid), ZERO)
    ss = sum((r.sales for r in short), ZERO)
    ms = sum((r.sales for r in valid), ZERO)
    margin = (
        (sp * ms * rules.short_weight + mp * ss * rules.medium_weight) / (ss * ms)
        if ss > ZERO and ms > ZERO
        else None
    )

    # Use the only defined revenue denominator for an entirely inactive
    # short window, including the diagnostic margin for slow-stage D/E.
    if ss == ZERO and sp == ZERO and ms > ZERO:
        margin = mp / ms * 100

    def answer(grade, action, reason):
        return GradeDecision(grade, action, reason, sp, mp, margin, len(short), len(valid))

    mixed = (sp < ZERO < mp) or (mp < ZERO < sp)
    if stage == "滞销期":
        # Never infer an entirely inactive/non-loss period from partial zeros
        # when actual financial days remain unknown (including an ad-only loss).
        if len(valid) < rules.medium_days and ss == ms == sp == mp == ZERO:
            return answer(None, "pending", "FINANCIAL_COVERAGE_INSUFFICIENT")
        if mixed and rules.mixed_profit is None:
            return answer(None, "pending", "MIXED_PROFIT_POLICY_PENDING")
        if mixed and rules.mixed_profit == MixedProfitPolicy.WEIGHTED_AMOUNT:
            loss = (sp * rules.short_weight + mp * rules.medium_weight) < ZERO
        else:
            loss = sp < ZERO or mp < ZERO
        # Never publish an E against a stale lifecycle after sales recovery.
        if turnover is None or turnover.low is not True:
            return answer(None, "pending", "LOW_TURNOVER_NOT_VERIFIED")
        return answer(
            "D" if loss else "E", "publish", "LOW_TURNOVER_LOSS" if loss else "LOW_TURNOVER_NONLOSS"
        )
    # A cost-only short window is a real loss, not an inactive window.
    if ss == ZERO and sp < ZERO:
        return answer("D", "publish", "ZERO_REVENUE_WITH_LOSS")
    if sp <= ZERO and mp <= ZERO and (sp < ZERO or mp < ZERO):
        return answer("D", "publish", "CONFIRMED_LOSS")
    if margin is None:
        reason = "NO_REVENUE_NO_ACTIVITY" if ss == ms == sp == mp == ZERO else "MARGIN_UNDEFINED"
        return answer(None, "pending", reason)
    grade = (
        "A"
        if margin > rules.a_above
        else "B"
        if margin >= rules.b_min
        else "C"
        if margin >= rules.c_min
        else "D"
    )
    return answer(grade, "publish", "MEDIUM_MARGIN_ONLY" if ss == ZERO else "WEIGHTED_MARGIN")


@dataclass(frozen=True)
class WorkflowIntent:
    stage: str | None
    action: Literal[
        "none", "enter_stage", "archive", "create_approved_clearance", "reuse_clearance", "pending"
    ]
    source: str
    approved_qty: Decimal | None = None
    auto_approve: bool = False
    archive_after_completion: bool = False
    compliance_disposal_only: bool = False
    reason: str = ""


def workflow_intent(
    *,
    event: Literal[
        "testing_pass",
        "testing_fail",
        "promotion_pass",
        "promotion_fail",
        "infringement",
        "forced_clearance_completed",
    ],
    confirmed_stock: Decimal | None = None,
    existing_active_clearance: bool = False,
    confirmed_completion_source: str | None = None,
    correction_conflict: bool = False,
) -> WorkflowIntent:
    """Plan only; persistence must make each event idempotent and auditable.

    Never use inferred stock to archive/approve. Caller must establish tag/event
    authority, identity, inventory scope and clearance completion provenance.
    """
    if correction_conflict:
        return WorkflowIntent(
            None, "pending", event, reason="RESULT_REVERSAL_REQUIRES_RECONCILIATION"
        )
    if event == "testing_pass":
        return WorkflowIntent("打品期", "enter_stage", event)
    if event == "promotion_pass":
        return WorkflowIntent(
            "启动期", "enter_stage", event, reason="WAIT_FOR_VERIFIED_NEW_WFS_RECEIPT"
        )
    forced = {"testing_fail", "promotion_fail", "infringement"}
    if event == "forced_clearance_completed":
        if confirmed_completion_source not in forced:
            return WorkflowIntent(
                None, "pending", event, reason="UNVERIFIED_FORCED_CLEARANCE_SOURCE"
            )
        return WorkflowIntent(
            "已归档",
            "archive",
            confirmed_completion_source,
            compliance_disposal_only=confirmed_completion_source == "infringement",
        )
    if event not in forced:
        raise ValueError("unsupported workflow event")
    disposal = event == "infringement"
    if not _quantity(confirmed_stock):
        return WorkflowIntent(
            None, "pending", event, compliance_disposal_only=disposal, reason="ACTUAL_STOCK_UNKNOWN"
        )
    if confirmed_stock == ZERO and not existing_active_clearance:
        return WorkflowIntent("已归档", "archive", event, compliance_disposal_only=disposal)
    if existing_active_clearance:
        # Existing task still needs reconciliation of intent/quantity and its
        # actual approved status. Do not claim approval or a stage change here.
        return WorkflowIntent(
            None,
            "reuse_clearance",
            event,
            archive_after_completion=True,
            compliance_disposal_only=disposal,
        )
    return WorkflowIntent(
        "清货期",
        "create_approved_clearance",
        event,
        approved_qty=confirmed_stock,
        auto_approve=True,
        archive_after_completion=True,
        compliance_disposal_only=disposal,
    )
