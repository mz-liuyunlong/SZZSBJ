"""Celery entry points for the scheduled alert scripts (first batch)."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.iam.feishu_service import FeishuDeliveryError, FeishuService

from . import recipients, service

logger = logging.getLogger(__name__)

RunFn = Callable[[Session, datetime], service.Evaluation]


def _outbound_enabled() -> bool:
    """Fail-closed external-send switch, separate from the notification studio."""
    return os.getenv("SZZSBJ_ALERT_SCRIPTS_OUTBOUND_ENABLED", "").strip().lower() == "true"


def _claim(session: Session, rule_code: str, run_date: str) -> bool:
    claimed = session.execute(
        text(
            """
            INSERT INTO ops_alert_script_runs (rule_code, run_date, status)
            VALUES (:rule_code, CAST(:run_date AS date), 'running')
            ON CONFLICT (rule_code, run_date) DO NOTHING
            RETURNING rule_code
            """
        ),
        {"rule_code": rule_code, "run_date": run_date},
    ).scalar()
    session.commit()
    return claimed is not None


def _finish(session: Session, rule_code: str, run_date: str, status: str, result: dict) -> None:
    session.execute(
        text(
            """
            UPDATE ops_alert_script_runs
            SET status=:status, summary=CAST(:summary AS jsonb), finished_at=now()
            WHERE rule_code=:rule_code AND run_date=CAST(:run_date AS date)
            """
        ),
        {
            "status": status,
            "summary": json.dumps(result, ensure_ascii=False, default=str),
            "rule_code": rule_code,
            "run_date": run_date,
        },
    )
    session.commit()


def _deliver(session: Session, evaluation: service.Evaluation, run_date: str) -> dict[str, object]:
    messages = list(evaluation.messages)
    unconfigured: list[str] = []
    for code, body in evaluation.broadcasts.items():
        targets = recipients.targets_for_rule(session, code)
        if not targets:
            unconfigured.append(code)
            continue
        for target in targets:
            messages.append(
                service.AlertMessage(
                    rule_code=code, target=target, object_key=f"{code}:broadcast", body=body
                )
            )
    if not _outbound_enabled():
        return {
            "delivered": 0,
            "dry_run": len(messages),
            "failed": 0,
            "messages": len(messages),
            "broadcast_unconfigured": unconfigured,
        }
    sender = FeishuService.from_settings()
    if not sender.enabled:
        return {
            "delivered": 0,
            "dry_run": 0,
            "failed": len(messages),
            "messages": len(messages),
            "broadcast_unconfigured": unconfigured,
        }
    delivered = failed = 0
    for message in messages:
        delivery_id = uuid5(
            NAMESPACE_URL,
            f"alert-script:{message.rule_code}:{run_date}:{message.target}:{message.object_key}",
        )
        try:
            sender.send_notice_text(
                chat_id=message.target, message=message.body, delivery_id=delivery_id
            )
            delivered += 1
        except (FeishuDeliveryError, TimeoutError):
            failed += 1
            logger.warning("alert_script_delivery_failed rule=%s", message.rule_code)
    return {
        "delivered": delivered,
        "dry_run": 0,
        "failed": failed,
        "messages": len(messages),
        "broadcast_unconfigured": unconfigured,
    }


def _run(rule_code: str, evaluator: RunFn) -> dict[str, object]:
    now = datetime.now(UTC)
    run_date = now.astimezone(service.SHANGHAI).date().isoformat()
    with get_session_factory()() as session:
        if not _claim(session, rule_code, run_date):
            return {"status": "already_ran", "rule_code": rule_code, "run_date": run_date}
        try:
            result = evaluator(session, now)
            delivery = _deliver(session, result, run_date)
            session.commit()
            summary = {
                "status": "succeeded",
                "rule_code": rule_code,
                "data_date": result.data_date.isoformat() if result.data_date else None,
                "skipped": result.skipped,
                "stats": result.stats,
                **delivery,
            }
            _finish(session, rule_code, run_date, "succeeded", summary)
            return summary
        except Exception:
            session.rollback()
            _finish(session, rule_code, run_date, "failed", {"rule_code": rule_code})
            logger.exception("alert_script_failed rule=%s", rule_code)
            raise


@celery_app.task(name="alert_scripts.sale_no_order", ignore_result=True)
def sale_no_order() -> dict[str, object]:
    return _run("SALE-01/02/03", service.evaluate_sale_no_order)


@celery_app.task(name="alert_scripts.sale_low_margin", ignore_result=True)
def sale_low_margin() -> dict[str, object]:
    return _run("SALE-04", service.evaluate_sale_low_margin)


@celery_app.task(name="alert_scripts.wfs_arrival", ignore_result=True)
def wfs_arrival() -> dict[str, object]:
    return _run("ARR-03", service.evaluate_wfs_arrival)


@celery_app.task(name="alert_scripts.wfs_no_ads", ignore_result=True)
def wfs_no_ads() -> dict[str, object]:
    return _run("ARR-04/05", service.evaluate_wfs_no_ads)


@celery_app.task(name="alert_scripts.prod_09", ignore_result=True)
def prod_09() -> dict[str, object]:
    return _run("PROD-09", service.evaluate_prod_09)
