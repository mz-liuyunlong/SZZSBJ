"""Celery entry points for the scheduled alert scripts (first batch)."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from celery import Task
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.iam.feishu_service import FeishuDeliveryError, FeishuService

from . import performance_broadcast, recipients, service

logger = logging.getLogger(__name__)

RunFn = Callable[[Session, datetime], service.Evaluation]


def _outbound_enabled() -> bool:
    """Fail-closed external-send switch, separate from the notification studio."""
    return os.getenv("SZZSBJ_ALERT_SCRIPTS_OUTBOUND_ENABLED", "").strip().lower() == "true"


def _claim(session: Session, rule_code: str, run_date: str) -> dict | None:
    claimed = session.execute(
        text(
            """
            INSERT INTO ops_alert_script_runs (rule_code, run_date, status)
            VALUES (:rule_code, CAST(:run_date AS date), 'running')
            ON CONFLICT (rule_code, run_date) DO UPDATE
            SET status='running', started_at=now(), finished_at=NULL
            WHERE ops_alert_script_runs.status='failed' AND :enabled
            RETURNING summary
            """
        ),
        {"rule_code": rule_code, "run_date": run_date, "enabled": _outbound_enabled()},
    ).scalar()
    session.commit()
    return claimed


def _save(session: Session, rule_code: str, run_date: str, status: str, result: dict) -> None:
    session.execute(
        text(
            """
            UPDATE ops_alert_script_runs
            SET status=CAST(:status AS varchar), summary=CAST(:summary AS jsonb),
                finished_at=CASE WHEN CAST(:status AS varchar)='running' THEN NULL ELSE now() END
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


def _receipt(target: str, key: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"ARR-05:{target}:{key}"))


def _mark(session: Session, code: str, keys: set[str], day: date | None) -> None:
    if keys:
        if day is None:
            raise ValueError("Missing ARR-05 data date")
        session.execute(
            text("""
            INSERT INTO ops_alert_script_marks(rule_code, object_key, marked_on)
            VALUES (:code, :key, :day) ON CONFLICT DO NOTHING
        """),
            [{"code": code, "key": key, "day": day} for key in sorted(keys)],
        )


def _deliver(
    session: Session, evaluation: service.Evaluation, run_date: str, summary: dict
) -> None:
    messages = list(evaluation.messages)
    unconfigured = summary["broadcast_unconfigured"]
    targets = []
    for code, body in evaluation.broadcasts.items():
        audience = list(dict.fromkeys(recipients.targets_for_rule(session, code)))
        if not audience:
            unconfigured.append(code)
        if code == "ARR-05":
            targets = audience
        for target in audience:
            messages.append(service.AlertMessage(code, target, f"{code}:broadcast", body))
    # W-05 SALE-01/02/03 extra configured groups/people (same candidate set,
    # one group-style digest per extra target; owner DMs are unchanged).
    extra_targets = recipients.extra_targets_for_rule(evaluation.rule_code)
    if extra_targets and evaluation.extra_body:
        already = {message.target for message in messages}
        for target in dict.fromkeys(extra_targets):
            if target in already:
                continue
            messages.append(
                service.AlertMessage(
                    evaluation.rule_code,
                    target,
                    f"{evaluation.rule_code}:extra",
                    evaluation.extra_body,
                )
            )
    summary["extra_targets"] = len(extra_targets)
    # PROD-09 includes unmatched rows in the group text, unlike owner DMs.
    summary["missing_owners"] = (
        0
        if evaluation.rule_code == "PROD-09"
        else evaluation.stats.get("owner_unmatched_skipped", 0)
        + evaluation.stats.get("arr-04_owner_unmatched", 0)
    )
    summary["messages"] = len(messages)
    if not _outbound_enabled():
        summary["dry_run"] = len(messages)
        return

    # ARR-05 is once per item, even when only part of a group succeeded yesterday.
    keys = set(evaluation.escalation_keys)
    receipts = set()
    if targets and keys:
        receipts = set(
            session.scalars(
                text("""
            SELECT object_key FROM ops_alert_script_marks
            WHERE rule_code='ARR-05-ACK' AND object_key=ANY(:ids)
        """),
                {"ids": [_receipt(t, k) for t in targets for k in keys]},
            )
        )
    sender = FeishuService.from_settings() if messages else None
    for message in messages:
        code, target, body = message.rule_code, message.target, message.body
        # Evaluators produce one daily digest per rule and recipient.
        identity = f"alert-script:{code}:{run_date}:{target}"
        pending = set()
        if code == "ARR-05":
            pending = {k for k in keys if _receipt(target, k) not in receipts}
            if keys and not pending:
                summary["deduplicated"] += 1
                continue
            if pending != keys:
                if evaluation.render_escalation is None:
                    raise ValueError("Missing escalation renderer")
                body = evaluation.render_escalation(pending)
            identity += json.dumps(sorted(pending))
        delivery_id = uuid5(NAMESPACE_URL, identity)
        if str(delivery_id) in summary["confirmed"]:
            summary["deduplicated"] += 1
            continue
        if not sender or not sender.enabled:
            summary["failed"] += 1
            continue
        try:
            if code == "PROD-09":
                sender.send_group_interactive_card(
                    chat_id=target, card=_prod09_card(body), delivery_id=delivery_id
                )
            else:
                sender.send_notice_text(chat_id=target, message=body, delivery_id=delivery_id)
        except (FeishuDeliveryError, TimeoutError):
            summary["failed"] += 1
            logger.warning("alert_script_delivery_failed rule=%s", code)
            continue
        summary["confirmed"].append(str(delivery_id))
        summary["delivered"] += 1
        new = {_receipt(target, k) for k in pending}
        try:
            if new:
                _mark(session, "ARR-05-ACK", new, evaluation.data_date)
                receipts.update(new)
            # Persist each acknowledgement before calling the next recipient.
            _save(session, evaluation.rule_code, run_date, "running", summary)
        except Exception:
            # The provider already confirmed. Preserve the exact item receipts in the
            # failed run so retry can restore them even if the retry's candidates differ.
            if new and evaluation.data_date:
                summary["pending_ack"] = {
                    "ids": sorted(new),
                    "day": evaluation.data_date.isoformat(),
                }
            raise
    if targets:
        complete = {k for k in keys if all(_receipt(t, k) in receipts for t in targets)}
        _mark(session, "ARR-05", complete, evaluation.data_date)


def _prod09_card(body: str) -> dict[str, Any]:
    """W-06: display-only interactive card for PROD-09 (no buttons/callback)."""
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {"tag": "plain_text", "content": "【下架待归档清理提醒】"},
        },
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": body}}],
    }


def notify_listing_snapshot_committed(session: Session) -> bool:
    """W-04: queue ARR-03 for the latest committed listing snapshot date.

    Called only after the sync transaction committed.  The ARR-03 claim key is
    the snapshot date (not the caller's calendar date), so a second sync on the
    same day can still evaluate a newer snapshot, while the same snapshot is
    never evaluated twice.
    """
    try:
        snapshot_date = session.scalar(
            text("SELECT max(snapshot_date_la) FROM fact_walmart_listing_inventory_daily")
        )
        if snapshot_date is None:
            return False
        wfs_arrival.delay(snapshot_date=snapshot_date.isoformat())
        return True
    except Exception:
        logger.warning("alert_script_arr03_trigger_failed", exc_info=True)
        return False


def _run(
    rule_code: str,
    evaluator: RunFn,
    task: Task,
    retry_day: str | None = None,
    *,
    claim_date: str | None = None,
) -> dict:
    now = datetime.now(UTC)
    run_date = claim_date or now.astimezone(service.SHANGHAI).date().isoformat()
    if rule_code == "ARR-03" and claim_date is None:
        with get_session_factory()() as snapshot_session:
            latest = snapshot_session.scalar(
                text("SELECT max(snapshot_date_la) FROM fact_walmart_listing_inventory_daily")
            )
        if latest is not None:
            run_date = latest.isoformat()
    if retry_day and retry_day != run_date:
        return {"status": "expired", "rule_code": rule_code, "run_date": retry_day}
    with get_session_factory()() as session:
        previous = _claim(session, rule_code, run_date)
        if previous is None:
            return {"status": "already_ran", "rule_code": rule_code, "run_date": run_date}
        summary = dict(
            rule_code=rule_code,
            status="running",
            confirmed=previous.get("confirmed", []),
            delivered=0,
            failed=0,
            dry_run=0,
            deduplicated=0,
            broadcast_unconfigured=[],
            extra_targets=0,
            attempt=previous.get("attempt", 0) + 1,
        )
        try:
            if recovery := previous.get("pending_ack"):
                summary["pending_ack"] = recovery
                _mark(
                    session, "ARR-05-ACK", set(recovery["ids"]), date.fromisoformat(recovery["day"])
                )
                session.commit()
                del summary["pending_ack"]
            result = evaluator(session, now)
            if result.rule_code != rule_code:
                raise ValueError("Mismatched alert rule")
            summary.update(
                data_date=result.data_date.isoformat() if result.data_date else None,
                skipped=result.skipped,
                stats=result.stats,
            )
            _deliver(session, result, run_date, summary)
            if not _outbound_enabled():
                status = "dry_run"
            elif (
                summary["failed"] or summary["broadcast_unconfigured"] or summary["missing_owners"]
            ):
                status = "failed"
            elif result.skipped and previous:
                # No fresh input does not prove that a previous failure was resolved.
                status = "failed"
            elif result.skipped:
                status = "skipped"
            else:
                status = "succeeded"
            summary["status"] = status
            _save(session, rule_code, run_date, status, summary)
        except Exception:
            session.rollback()
            logger.exception("alert_script_failed rule=%s", rule_code)
            status = "failed"
            summary["execution_error"] = True
            summary["status"] = status
            _save(session, rule_code, run_date, status, summary)
    if status == "failed" and _outbound_enabled():
        raise task.retry(
            exc=RuntimeError(f"alert_script_failed:{rule_code}"),
            kwargs={"retry_day": run_date},
            countdown=30 * 2**task.request.retries,
            max_retries=3,
        )
    if summary.get("execution_error"):
        raise RuntimeError(f"alert_script_failed:{rule_code}")
    return summary


@celery_app.task(name="alert_scripts.sale_no_order", bind=True, ignore_result=True)
def sale_no_order(self: Task, retry_day: str | None = None) -> dict[str, object]:
    return _run("SALE-01/02/03", service.evaluate_sale_no_order, self, retry_day)


@celery_app.task(name="alert_scripts.sale_low_margin", bind=True, ignore_result=True)
def sale_low_margin(self: Task, retry_day: str | None = None) -> dict[str, object]:
    return _run("SALE-04", service.evaluate_sale_low_margin, self, retry_day)


@celery_app.task(name="alert_scripts.wfs_arrival", bind=True, ignore_result=True)
def wfs_arrival(
    self: Task, retry_day: str | None = None, snapshot_date: str | None = None
) -> dict[str, object]:
    return _run("ARR-03", service.evaluate_wfs_arrival, self, retry_day, claim_date=snapshot_date)


@celery_app.task(name="alert_scripts.wfs_no_ads", bind=True, ignore_result=True)
def wfs_no_ads(self: Task, retry_day: str | None = None) -> dict[str, object]:
    return _run("ARR-04/05", service.evaluate_wfs_no_ads, self, retry_day)


@celery_app.task(name="alert_scripts.prod_09", bind=True, ignore_result=True)
def prod_09(self: Task, retry_day: str | None = None) -> dict[str, object]:
    return _run("PROD-09", service.evaluate_prod_09, self, retry_day)


def _evaluate_report_03(session: Session, now: datetime) -> service.Evaluation:
    return performance_broadcast.evaluate_performance_broadcast(session, "REPORT-03", now)


def _evaluate_report_04(session: Session, now: datetime) -> service.Evaluation:
    return performance_broadcast.evaluate_performance_broadcast(session, "REPORT-04", now)


def _evaluate_report_05(session: Session, now: datetime) -> service.Evaluation:
    return performance_broadcast.evaluate_performance_broadcast(session, "REPORT-05", now)


@celery_app.task(name="alert_scripts.report_03", bind=True, ignore_result=True)
def report_03(self: Task, retry_day: str | None = None) -> dict[str, object]:
    return _run("REPORT-03", _evaluate_report_03, self, retry_day)


@celery_app.task(name="alert_scripts.report_04", bind=True, ignore_result=True)
def report_04(self: Task, retry_day: str | None = None) -> dict[str, object]:
    return _run("REPORT-04", _evaluate_report_04, self, retry_day)


@celery_app.task(name="alert_scripts.report_05", bind=True, ignore_result=True)
def report_05(self: Task, retry_day: str | None = None) -> dict[str, object]:
    return _run("REPORT-05", _evaluate_report_05, self, retry_day)
