"""Compatibility for retired Listing Celery task names and historical schedule helpers."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.celery_app import celery_app
from app.modules.listing_rule_config.models import ListingGradeRuleVersion
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CHINA_TZ = ZoneInfo("Asia/Shanghai")


def rule_is_due(row: ListingGradeRuleVersion | None, now: datetime) -> bool:
    config = (
        ListingGradeRuleConfig.model_validate(row.config_json)
        if row is not None
        else ListingGradeRuleConfig()
    )
    if row is not None and now < row.effective_from:
        return False
    return now.astimezone(CHINA_TZ).strftime("%H:%M") >= config.execution_time


def _lifecycle_ready(session, *, today, cutoff, version, before=None) -> bool:
    """Require the same completed lifecycle run; optionally fence diagnostic chronology."""
    # LISTING_AUTO_CHAIN_ORDER_GUARD_V2
    row = (
        session.execute(
            text("""
            SELECT status, cutoff_date_la, rule_version, finished_at
            FROM biz_listing_lifecycle_auto_runs
            WHERE schedule_date_cn=:today
        """),
            {"today": today},
        )
        .mappings()
        .first()
    )
    return bool(
        row
        and row["status"] == "succeeded"
        and row["cutoff_date_la"] == cutoff
        and row["rule_version"] == version
        and (before is None or (row["finished_at"] is not None and row["finished_at"] <= before))
    )


@celery_app.task(name="listing_evaluation.scheduler_tick", ignore_result=True)
def scheduler_tick() -> None:
    """Retired broker name; scheduling belongs to the governed task center."""
    return None


@celery_app.task(name="listing_lifecycle.scheduler_tick", ignore_result=True)
def lifecycle_scheduler_tick() -> None:
    """Retired broker name; never run a competing lifecycle writer."""
    return None


@celery_app.task(name="listing_evaluation.publish_grade_run", ignore_result=False)
def publish_grade_run(run_id: str) -> dict[str, int]:
    """Reject old explicit publication requests; use the governed task center."""
    raise RuntimeError("LISTING_LEGACY_PUBLICATION_RETIRED")
