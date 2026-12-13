"""Single calculation-cycle authority for Listing tasks and read-only preflight."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID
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
    manual_task_id: UUID | None = None

    @property
    def schedule_date_cn(self) -> date:
        return self.scheduled_at.date()


def resolve_listing_cycle(
    session: Session,
    *,
    now: datetime,
    scheduled: bool = False,
    manual: bool = False,
    manual_task_id: UUID | None = None,
) -> ListingCalculationCycle:
    """Resolve the automatic slot or an explicit calculation at the supplied instant.

    A manual request uses the currently effective rule and the same LA closing
    lag, independently of whether today's scheduled time has arrived.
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
    if (scheduled and manual) or (manual_task_id is not None and not manual):
        raise ValueError("LISTING_CALCULATION_MODE_INVALID")
    if manual:
        return ListingCalculationCycle(
            rule_version=rule.version if rule is not None else 0,
            config=config,
            scheduled_at=now.astimezone(CHINA),
            cutoff_date_la=rating_cutoff_la(now),
            manual_task_id=manual_task_id,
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
