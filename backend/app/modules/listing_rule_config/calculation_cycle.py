"""Single calculation-cycle authority for Listing tasks and read-only preflight."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.listing_rule_config.evaluation import rating_cutoff_la
from app.modules.listing_rule_config.models import ListingGradeRuleVersion
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CHINA = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class ListingCalculationCycle:
    rule_version: int
    config: ListingGradeRuleConfig
    scheduled_at: datetime
    cutoff_date_la: date

    @property
    def schedule_date_cn(self) -> date:
        return self.scheduled_at.date()


def resolve_listing_cycle(
    session: Session, *, now: datetime, scheduled: bool = False
) -> ListingCalculationCycle:
    """Pin the currently effective rule and latest due China-time cycle.

    Preserve the formal task's fail-closed behavior for a rule not effective
    at the selected cycle. Both callers must use this exact resolver.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    rule = session.scalar(
        select(ListingGradeRuleVersion)
        .where(ListingGradeRuleVersion.effective_from <= now)
        .order_by(ListingGradeRuleVersion.version.desc())
        .limit(1)
    )
    config = (
        ListingGradeRuleConfig.model_validate(rule.config_json)
        if rule is not None
        else ListingGradeRuleConfig()
    )
    hour, minute = map(int, config.execution_time.split(":"))
    cycle = now.astimezone(CHINA).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now < cycle:
        if scheduled:
            raise RuntimeError("LISTING_SCHEDULE_NOT_DUE")
        cycle -= timedelta(days=1)
    if rule is not None and rule.effective_from > cycle:
        raise RuntimeError("LISTING_RULE_CYCLE_NOT_EFFECTIVE")
    return ListingCalculationCycle(
        rule_version=rule.version if rule is not None else 0,
        config=config,
        scheduled_at=cycle,
        cutoff_date_la=rating_cutoff_la(cycle),
    )
