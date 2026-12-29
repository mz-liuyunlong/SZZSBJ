"""Read-only schedule projection for the current environment. Never enqueue work."""

import os
from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from celery.schedules import ParseException, crontab
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncConfig
from app.modules.integration_sync.scheduler import next_cron_instant
from app.modules.integration_sync.walmart_bill_catalog import WALMART_BILL_SYNC_SPEC

LOCAL = ZoneInfo("Asia/Taipei")


class Plan(BaseModel):
    state: Literal["enabled", "disabled", "missing", "invalid", "overdue"]
    frequency: str | None = None
    next_at: datetime | None = None


class ScheduleBoard(BaseModel):
    environment: Literal["production", "staging", "local"]
    lingxing: Plan
    walmart: Plan


def describe(schedule: crontab, expression: str) -> str:
    # Translate the weekday too when the UTC time crosses midnight.
    if len(schedule.month_of_year) == 12 and len(schedule.day_of_month) == 31:
        slots = sorted((h, m) for h in schedule.hour for m in schedule.minute)
        if len(slots) <= 6:
            labels = []
            for h, m in slots:
                shift, hour = divmod(h + 8, 24)
                days = sorted((d + shift) % 7 for d in schedule.day_of_week)
                prefix = (
                    "每天"
                    if len(days) == 7
                    else "每周" + "、".join("日一二三四五六"[d] for d in days)
                )
                labels.append(f"{prefix} {hour:02}:{m:02}")
            return "，".join(labels)
        if len(schedule.day_of_week) == 7 and len(schedule.hour) == 24:
            if len(schedule.minute) == 1:
                return f"每小时 {min(schedule.minute):02} 分"
            step = 60 // len(schedule.minute)
            if schedule.minute == set(range(0, 60, step)):
                return f"每 {step} 分钟"
    return f"UTC Cron {expression}"


def plan(expression: str | None, enabled: bool, now: datetime, due: datetime | None = None) -> Plan:
    if not expression:
        return Plan(state="invalid" if enabled else "disabled")
    try:
        cron = crontab.from_string(expression)
        frequency = describe(cron, expression)
        if not enabled:
            return Plan(state="disabled", frequency=frequency)
        following = next_cron_instant(expression, now)
        overdue = due is not None and due < now
        return Plan(
            state="overdue" if overdue else "enabled",
            frequency=frequency,
            next_at=(due if due and not overdue else following).astimezone(LOCAL),
        )
    except (ValueError, TypeError, ParseException, OverflowError):
        return Plan(state="invalid" if enabled else "disabled")


def walmart_plan(now: datetime) -> Plan:
    from app.celery_app import celery_app

    entry = celery_app.conf.beat_schedule.get("walmart-bills-recon-payout-weekly")
    if not entry:
        return Plan(state="disabled")
    rule = entry.get("schedule")
    if not isinstance(rule, crontab) or celery_app.conf.timezone != "UTC":
        return Plan(state="invalid")
    fields = (rule.minute, rule.hour, rule.day_of_month, rule.month_of_year, rule.day_of_week)
    expr = " ".join(
        "*" if len(values) == size else ",".join(map(str, sorted(values)))
        for values, size in zip(fields, (60, 24, 31, 12, 7), strict=True)
    )
    return plan(expr, True, now)


def read_schedules(db: Session) -> ScheduleBoard:
    now = datetime.now(UTC)
    row = db.execute(
        select(IntegrationSyncConfig, IntegrationInterface.outbound_enabled)
        .join(IntegrationInterface, IntegrationInterface.id == IntegrationSyncConfig.interface_id)
        .where(
            IntegrationInterface.provider == "lingxing",
            IntegrationInterface.interface_key == WALMART_BILL_SYNC_SPEC.interface_key,
            IntegrationSyncConfig.source_account_ref == "primary",
        )
    ).one_or_none()
    lx = Plan(state="missing")
    if row:
        cfg, outbound = row
        lx = plan(
            cfg.schedule_cron,
            outbound and cfg.is_enabled and cfg.schedule_enabled,
            now,
            cfg.next_run_at,
        )
    env = os.getenv("APP_ENV", "").strip().lower()
    return ScheduleBoard(
        environment="production"
        if env == "production"
        else "staging"
        if env == "staging"
        else "local",
        lingxing=lx,
        walmart=walmart_plan(now),
    )
