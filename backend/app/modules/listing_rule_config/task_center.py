"""Listing daily computation through the existing governed integration task center.

There is one global configuration. Its synthetic source scope is available only
with access to all real Listing source accounts. The business rule controls the
schedule. This module consumes validated Daily Sales input; it never modifies it.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import event, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.config import AppEnvironment, get_database_url, get_settings
from app.db.session import get_engine, get_session_factory
from app.modules.data_pages.models import ListingManagementCurrentMart
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncLock,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    IntegrationSyncRunWorkItem,
)
from app.modules.listing_rule_config.automation import process_lifecycle_batch, verify_schema
from app.modules.listing_rule_config.batch import ListingEvaluationBatchService
from app.modules.listing_rule_config.calculation_cycle import CHINA, resolve_listing_cycle
from app.modules.listing_rule_config.grade_publication import ListingGradePublicationService
from app.modules.listing_rule_config.models import (
    ListingEvaluationRun,
    ListingEvaluationSnapshot,
    ListingGradeRuleVersion,
)
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

PROVIDER = "internal"
INTERFACE_KEY = "listingLifecycleGrade"
HANDLER_KEY = "internal.listing.lifecycle_grade.v1"
ACCOUNT = "system:listing-evaluation"
ENDPOINT = "/internal/listing/lifecycle-grade"
LOCK_IDS = (2406251074, 2406251026)


def is_listing_interface(interface):
    # Reject unrelated providers before inspecting the internal handler contract.
    if (
        interface is None
        or getattr(interface, "provider", None) != PROVIDER
        or getattr(interface, "interface_key", None) != INTERFACE_KEY
    ):
        return False
    return (
        getattr(interface, "method", None) == "POST"
        and getattr(interface, "endpoint_path", None) == ENDPOINT
        and getattr(interface, "request_kind", None) == "offset_page"
        and getattr(interface, "handler_key", None) == HANDLER_KEY
    )


def restrict_global_scope(session, allowed):
    actual = frozenset(
        session.scalars(select(ListingManagementCurrentMart.source_account_ref).distinct()).all()
    )
    if not actual or not actual.issubset(allowed):
        return frozenset(allowed) - {ACCOUNT}
    return allowed


def cron_for_time(value):
    hour, minute = map(int, value.split(":"))
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        raise ValueError("LISTING_TIME_INVALID")
    return f"{minute} {(hour - 8) % 24} * * *"


def validate_schedule_edit(config, values):
    # Allow pause/resume. Do not let a second schedule silently override the rule.
    cron = values.get("schedule_cron", config.schedule_cron)
    if cron not in (None, config.schedule_cron):
        raise ApiError(code="LISTING_SCHEDULE_RULE_MANAGED", status_code=409)
    if "schedule_cron" in values and cron is None:
        values["schedule_cron"] = config.schedule_cron


def sync_rule_schedule(session, row):
    # Existing DBs without a registered task need no new configuration here.
    config = session.scalar(
        select(IntegrationSyncConfig)
        .join(IntegrationInterface)
        .where(
            IntegrationInterface.provider == PROVIDER,
            IntegrationInterface.interface_key == INTERFACE_KEY,
            IntegrationSyncConfig.source_account_ref == ACCOUNT,
        )
        .with_for_update()
    )
    if config is None:
        return
    rule = ListingGradeRuleConfig.model_validate(row.config_json)
    config.schedule_cron = cron_for_time(rule.execution_time)
    config.next_run_at = row.effective_from if config.schedule_enabled else None


def assert_write_target():
    from app.modules.listing_rule_config.evaluation_publication import is_local_test_bind

    cfg = get_settings()
    url = get_database_url(cfg)
    if cfg.app_env is AppEnvironment.PRODUCTION:
        if url.database == "szzsbj_app" and cfg.listing_lifecycle_production_approved:
            return
    elif cfg.app_env in {AppEnvironment.LOCAL, AppEnvironment.TEST} and is_local_test_bind(url):
        return
    elif cfg.app_env is AppEnvironment.LOCAL:
        # Preserve the existing legacy isolated-development contract.
        if url.host in ("localhost", "127.0.0.1", "::1") and url.port == 55433 and not url.query:
            return
    raise RuntimeError("LISTING_WRITE_TARGET_BLOCKED")


def flags_ready(settings):
    return all(
        (
            settings.listing_lifecycle_auto_enabled,
            settings.listing_evaluation_scheduler_enabled,
            settings.listing_evaluation_publish_enabled,
            settings.listing_evaluation_preview_enabled,
            settings.app_env != AppEnvironment.PRODUCTION
            or settings.listing_lifecycle_production_approved,
        )
    )


def bootstrap(session):
    """Explicit deployment registration; the first config is enabled and queues a full run.

    Repeat registration never overwrites an operator's pause or queues a duplicate.
    No external calls or source proof generation are performed by registration.
    """
    from app.modules.listing_rule_config.service import next_rating_time_utc

    now = datetime.now(UTC)
    verify_schema(session)
    it = IntegrationInterface.__table__
    ct = IntegrationSyncConfig.__table__
    session.execute(
        insert(it)
        .values(
            id=uuid4(),
            provider=PROVIDER,
            interface_key=INTERFACE_KEY,
            display_name="Listing生命周期与等级计算",
            method="POST",
            endpoint_path=ENDPOINT,
            request_kind="offset_page",
            handler_key=HANDLER_KEY,
            contract_version="v1",
            outbound_enabled=True,
        )
        .on_conflict_do_nothing(index_elements=[it.c.provider, it.c.interface_key])
    )
    interface = session.scalar(
        select(IntegrationInterface)
        .where(
            IntegrationInterface.provider == PROVIDER,
            IntegrationInterface.interface_key == INTERFACE_KEY,
        )
        .with_for_update()
    )
    if not is_listing_interface(interface):
        raise RuntimeError("LISTING_TASK_CONTRACT_INVALID")
    assert interface is not None
    rule = session.scalar(
        select(ListingGradeRuleVersion).order_by(ListingGradeRuleVersion.version.desc()).limit(1)
    )
    config = (
        ListingGradeRuleConfig.model_validate(rule.config_json)
        if rule
        else ListingGradeRuleConfig()
    )
    next_run = next_rating_time_utc(now, config.execution_time)
    if rule is not None:
        next_run = max(next_run, rule.effective_from)
    result = session.execute(
        insert(ct)
        .values(
            id=uuid4(),
            interface_id=interface.id,
            source_account_ref=ACCOUNT,
            is_enabled=True,
            schedule_enabled=True,
            schedule_timezone="UTC",
            schedule_cron=cron_for_time(config.execution_time),
            next_run_at=next_run,
            max_attempts=3,
        )
        .on_conflict_do_nothing(index_elements=[ct.c.interface_id, ct.c.source_account_ref])
        .returning(ct.c.id)
    ).scalar_one_or_none()
    if result is None:
        return None
    run_id = uuid4()
    run = IntegrationSyncRun(
        id=run_id,
        config_id=result,
        interface_id=interface.id,
        provider=PROVIDER,
        interface_key=INTERFACE_KEY,
        source_account_ref=ACCOUNT,
        trigger_type="manual",
        status="queued",
        idempotency_key="listing-lifecycle-grade-initial-v1",
        requested_by="deployment",
        reason="initial_full_calculation",
        queued_at=now,
    )
    session.add(run)
    session.flush()
    session.add(
        IntegrationSyncRunEvent(
            run_id=run_id,
            sequence_no=1,
            event_type="state_transition",
            to_status="queued",
            message_code="SYNC_RUN_QUEUED",
            occurred_at=now,
            actor_ref="deployment",
        )
    )
    return run_id


def _fence(session, run_id):
    """Fence every business commit with the existing task-center lease."""
    from app.modules.integration_sync.execution import LOCK_LEASE_DURATION

    with session.no_autoflush:
        lease = session.scalar(
            select(IntegrationSyncLock)
            .where(
                IntegrationSyncLock.run_id == run_id,
            )
            .with_for_update()
        )
        now = datetime.now(UTC)
        if lease is None or lease.expires_at <= now:
            raise RuntimeError("LISTING_TASK_LEASE_LOST")
        lease.heartbeat_at = now
        lease.expires_at = now + LOCK_LEASE_DURATION


def _step(session, run_id, ordinal, label):
    row = IntegrationSyncRunWorkItem(
        id=uuid4(),
        run_id=run_id,
        ordinal=ordinal,
        request_kind="offset_page",
        scope_key=label,
        status="running",
        attempt_count=1,
        offset_value=0,
        length_value=1,
        request_safe_params={"phase": label},
        started_at=datetime.now(UTC),
    )
    session.add(row)
    session.commit()
    return row


def _finish_step(session, row, counts, error=None):
    row.request_safe_params = {**row.request_safe_params, **counts}
    row.response_count = int(counts.get("examined", 0))
    row.status = "failed" if error else "succeeded"
    row.error_code = error
    row.error_message = error
    row.finished_at = datetime.now(UTC)
    session.commit()


def _lifecycle(session, *, today, cutoff, config, version):
    verify_schema(session)
    params = {"today": today, "cutoff": cutoff, "version": version, "now": datetime.now(UTC)}
    row = (
        session.execute(
            text("""
        SELECT status, cutoff_date_la, rule_version, started_at, finished_at,
               examined, updated, unchanged, skipped, skipped_reasons_json
        FROM biz_listing_lifecycle_auto_runs WHERE schedule_date_cn=:today
    """),
            params,
        )
        .mappings()
        .first()
    )
    if row is not None:
        if row["cutoff_date_la"] != cutoff or row["rule_version"] != version:
            raise RuntimeError("LISTING_LIFECYCLE_RUN_SCOPE_CHANGED")
        if row["status"] == "succeeded":
            return {
                "examined": row["examined"],
                "updated": row["updated"],
                "unchanged": row["unchanged"],
                "skipped": row["skipped"],
                "reasons": row["skipped_reasons_json"] or {},
                "newly_updated": 0,
            }, row["finished_at"]
        # Both legacy advisory locks are held: no other computation can be active.
        # Same-day retries preserve already written immutable lifecycle history.
        session.execute(
            text("""
            UPDATE biz_listing_lifecycle_auto_runs SET status='running', started_at=:now,
                finished_at=NULL, error_code=NULL WHERE schedule_date_cn=:today
        """),
            params,
        )
    else:
        session.execute(
            text("""
            INSERT INTO biz_listing_lifecycle_auto_runs
                (schedule_date_cn,cutoff_date_la,status,rule_version,started_at)
            VALUES (:today,:cutoff,'running',:version,:now)
        """),
            params,
        )
    session.commit()
    try:
        result = process_lifecycle_batch(
            session, cutoff=cutoff, config=config, rule_version=version, dry_run=False
        )
        import json

        finished = datetime.now(UTC)
        counts = {
            "examined": result.examined,
            "updated": result.updated,
            "unchanged": result.unchanged,
            "skipped": result.skipped,
            "reasons": result.skipped_reasons,
            "newly_updated": result.updated,
        }
        session.execute(
            text("""
            UPDATE biz_listing_lifecycle_auto_runs SET status='succeeded',
                examined=:examined, updated=:updated, unchanged=:unchanged, skipped=:skipped,
                skipped_reasons_json=CAST(:reason_json AS jsonb), finished_at=:finished
            WHERE schedule_date_cn=:today AND status='running'
        """),
            {
                **params,
                **counts,
                "reason_json": json.dumps(result.skipped_reasons),
                "finished": finished,
            },
        )
        session.commit()
        return counts, finished
    except Exception:
        session.rollback()
        session.execute(
            text("""
            UPDATE biz_listing_lifecycle_auto_runs SET status='failed',
                error_code='LIFECYCLE_AUTO_EXECUTION_FAILED', finished_at=:now
            WHERE schedule_date_cn=:today AND status='running'
        """),
            {**params, "now": datetime.now(UTC)},
        )
        session.commit()
        raise


def _grades(session, *, today, cutoff, version, finished, config, manual):
    if finished is None:
        raise RuntimeError("LISTING_LIFECYCLE_FINISH_REQUIRED")
    old = session.scalar(
        select(ListingEvaluationRun).where(ListingEvaluationRun.schedule_date_cn == today)
    )
    if old is not None:
        if old.batch_checkpoint is not None:
            raise RuntimeError("LISTING_BATCH_LEGACY_RETRY_BLOCKED")
        if old.rule_version != version or old.cutoff_date_la != cutoff:
            raise RuntimeError("LISTING_GRADE_RUN_SCOPE_CHANGED")
        stale = old.started_at is None or old.started_at < finished
        # Recover an abandoned, unpublished computation only. Published snapshots
        # are immutable; never delete them just to enable a same-day re-run.
        published = session.scalar(
            select(func.count())
            .select_from(ListingEvaluationSnapshot)
            .where(
                ListingEvaluationSnapshot.run_id == old.id,
                ListingEvaluationSnapshot.published.is_(True),
            )
        )
        if stale or old.status in {"queued", "running", "partial"}:
            if published or not manual:
                raise RuntimeError("LISTING_GRADE_RUN_NEEDS_SAFE_RETRY")
            old.status = "failed"
            old.error_code = "LISTING_UNPUBLISHED_RETRY"
            session.commit()
        elif manual and old.status == "succeeded" and not published:
            # No official snapshot exists yet. A new complete diagnostic may
            # legitimately use financial facts that arrived since the first run.
            old.status = "failed"
            old.error_code = "LISTING_UNPUBLISHED_RETRY"
            session.commit()
        elif old.status == "failed" and published:
            raise RuntimeError("LISTING_GRADE_PUBLISHED_RETRY_BLOCKED")
    run_id = ListingEvaluationBatchService(session).run_daily_diagnostic(
        schedule_date_cn=today,
        cutoff_date_la=cutoff,
        batch_size=50,
        expected_rule_version=version,
    )
    run = session.get(ListingEvaluationRun, run_id)
    if (
        run is None
        or run.status != "succeeded"
        or run.rule_version != version
        or run.cutoff_date_la != cutoff
        or run.started_at is None
        or run.started_at < finished
    ):
        raise RuntimeError("LISTING_GRADE_RUN_NOT_VERIFIED")
    # The existing publisher revalidates each Daily Sales input window.
    publication = ListingGradePublicationService(session).publish_run(run_id=run_id, automatic=True)
    # The authoritative snapshots, not candidate counters, determine publication.
    snapshots = session.scalars(
        select(ListingEvaluationSnapshot).where(ListingEvaluationSnapshot.run_id == run_id)
    ).all()
    eligible = [
        s
        for s in snapshots
        if not s.currently_archived
        and s.current_lifecycle in config.included_stages
        and s.current_lifecycle not in {"清货期", "已归档"}
    ]
    pending = [s for s in eligible if not s.published]
    reasons = Counter(str(reason) for s in pending for reason in (s.evidence_json or []))
    return {
        "examined": len(snapshots),
        "eligible": len(eligible),
        "published": sum(s.published for s in snapshots),
        "pending": len(pending),
        "newly_published": publication.published,
        "reasons": dict(reasons.most_common(30)),
        "evaluation_run_id": str(run_id),
    }


def _execute_evaluation_step(session, *, current, cycle):
    """Commit bounded Listing batches and durable progress under the task lease."""
    from app.modules.integration_sync.repository import IntegrationSyncRepository
    from app.modules.listing_rule_config.evaluation_cycle import (
        execute_task_center_cycle,
        task_center_counts,
    )
    from app.modules.listing_rule_config.evaluation_publication import (
        assert_evaluation_write_target,
    )

    assert_evaluation_write_target(session)
    verify_schema(session)
    current.work_items_total = 1
    now = datetime.now(UTC)
    work = IntegrationSyncRunWorkItem(
        id=uuid4(),
        run_id=current.id,
        ordinal=1,
        request_kind="offset_page",
        scope_key="v3_lifecycle_grade_workflow",
        status="running",
        attempt_count=1,
        offset_value=0,
        length_value=1,
        request_safe_params={"phase": "v3_lifecycle_grade_workflow"},
        started_at=now,
    )
    session.add(work)
    repo = IntegrationSyncRepository(session)

    def update_progress(counts):
        work.request_safe_params = {**work.request_safe_params, **counts}
        work.response_count = counts["examined"]
        current.records_seen = counts["examined"]
        current.records_written = sum(
            counts[key]
            for key in (
                "stage_changes",
                "grade_published",
                "grade_cleared",
                "workflow_exit_changes",
            )
        )

    def record_batch(result, counts):
        update_progress(counts)
        for failure in result["failed_listings"]:
            repo.record_business_anomaly(
                run_id=current.id,
                account=ACCOUNT,
                interface_key=INTERFACE_KEY,
                business_date=cycle.cutoff_date_la,
                error_code=failure["error_code"],
                subject_key=f"listing:{failure['listing_id']}",
                details=failure,
            )

    outcome = execute_task_center_cycle(session, cycle=cycle, on_batch=record_batch)
    counts = task_center_counts(outcome)
    update_progress(counts)
    # Pending business evidence is not a failed execution. The evaluation run
    # still records partial, and the task event exposes the blocked count.
    pending = counts["blocked"] > 0
    error = "LISTING_ITEM_EXECUTION_FAILED" if counts["failed"] else None
    finished = datetime.now(UTC)
    work.status = "failed" if error else "succeeded"
    work.error_code = error
    work.error_message = error
    work.finished_at = finished
    current.work_items_succeeded = 0 if error else 1
    current.work_items_failed = int(bool(error))
    current.status = "failed" if error else "succeeded"
    current.error_code = error
    current.error_message = error
    current.finished_at = finished
    session.add(
        IntegrationSyncRunEvent(
            run_id=current.id,
            sequence_no=repo.next_event_sequence(current.id),
            event_type="state_transition",
            from_status="running",
            to_status=current.status,
            message_code=error or (
                "LISTING_V3_EVIDENCE_PENDING" if pending else "SYNC_RUN_SUCCEEDED"
            ),
            safe_details={
                "mode": "listing_evaluation",
                "counts": counts,
                "evidence_pending": pending,
                "failed_listings": outcome["failed_listings"],
                "evaluation_run_id": outcome["run_id"],
                "production_ready": False,
                "calculation_cycle": {
                    "rule_version": cycle.rule_version,
                    "schedule_date_cn": cycle.schedule_date_cn.isoformat(),
                    "scheduled_at": cycle.scheduled_at.isoformat(),
                    "cutoff_date_la": cycle.cutoff_date_la.isoformat(),
                },
            },
            occurred_at=finished,
            actor_ref="worker",
        )
    )
    # Final evaluation status and terminal task event share the lease-fenced commit.
    session.commit()


def execute_listing(service, run):
    """Execute under the normal integration lease and both legacy advisory locks."""
    run_id = run.id
    try:
        assert_write_target()
        if not flags_ready(get_settings()):
            raise RuntimeError("LISTING_TASK_FLAGS_DISABLED")
        if run.source_account_ref != ACCOUNT or run.trigger_type not in {
            "manual",
            "schedule",
            "retry",
        }:
            raise RuntimeError("LISTING_TASK_SCOPE_INVALID")
        engine = get_engine()
        from app.modules.listing_rule_config.evaluation_publication import select_evaluation_route

        evaluation_route_selected = select_evaluation_route(engine, get_settings())
        # Use the existing worker's durable run, but independent physical advisory lock.
        trigger = run.trigger_type
        service.session.rollback()
        with engine.connect() as lock_connection:
            held = []
            try:
                for key in LOCK_IDS:
                    if not lock_connection.scalar(
                        text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
                    ):
                        raise RuntimeError("LISTING_CALCULATION_ALREADY_RUNNING")
                    held.append(key)
                lock_connection.commit()
                # V3 fixture requests the same advisory keys transactionally.
                # On the lock-owning physical connection these requests are reentrant;
                # the normal V2 engine/session behavior is unchanged elsewhere.
                bind = lock_connection if evaluation_route_selected else engine
                with Session(bind=bind, autoflush=False, expire_on_commit=False) as session:

                    def guard(s):
                        # Releasing a SAVEPOINT is not an outer business commit.
                        # Keep the lease fence on the authoritative commit only.
                        if not s.in_nested_transaction():
                            _fence(s, run_id)

                    event.listen(session, "before_commit", guard)
                    current = session.get(IntegrationSyncRun, run_id)
                    if current is None or current.status != "running":
                        raise RuntimeError("LISTING_TASK_LEASE_LOST")
                    now = datetime.now(UTC)
                    today = now.astimezone(CHINA).date()
                    # Do not treat a queued yesterday's scheduled run as today's execution.
                    if current.queued_at.astimezone(CHINA).date() != today:
                        raise RuntimeError("LISTING_TASK_EXPIRED_DAY")
                    cycle = resolve_listing_cycle(session, now=now, scheduled=trigger == "schedule")
                    config = cycle.config
                    version = cycle.rule_version
                    today = cycle.schedule_date_cn
                    cutoff = cycle.cutoff_date_la
                    if evaluation_route_selected:
                        _execute_evaluation_step(session, current=current, cycle=cycle)
                        return
                    current.work_items_total = 2
                    session.commit()
                    work = _step(session, run_id, 1, "lifecycle")
                    lifecycle, finished = _lifecycle(
                        session, today=today, cutoff=cutoff, config=config, version=version
                    )
                    _finish_step(session, work, lifecycle)
                    current.work_items_succeeded = 1
                    current.records_written = int(lifecycle["newly_updated"])
                    session.commit()
                    work = _step(session, run_id, 2, "grade_publication")
                    grades = _grades(
                        session,
                        today=today,
                        cutoff=cutoff,
                        version=version,
                        finished=finished,
                        config=config,
                        manual=trigger != "schedule",
                    )
                    error = "LISTING_GRADE_EVIDENCE_PENDING" if grades["pending"] else None
                    _finish_step(session, work, grades, error)
                    current.work_items_succeeded = 1 if error else 2
                    current.work_items_failed = int(bool(error))
                    current.records_seen = grades["examined"]
                    current.records_written = (
                        int(lifecycle["newly_updated"]) + grades["newly_published"]
                    )
                    current.status = "failed" if error else "succeeded"
                    current.error_code = error
                    current.error_message = error
                    current.finished_at = datetime.now(UTC)
                    from app.modules.integration_sync.repository import IntegrationSyncRepository

                    repo = IntegrationSyncRepository(session)
                    session.add(
                        IntegrationSyncRunEvent(
                            run_id=run_id,
                            sequence_no=repo.next_event_sequence(run_id),
                            event_type="state_transition",
                            from_status="running",
                            to_status=current.status,
                            message_code=error or "SYNC_RUN_SUCCEEDED",
                            safe_details={
                                "lifecycle": lifecycle,
                                "grade": grades,
                                "calculation_cycle": {
                                    "rule_version": version,
                                    "schedule_date_cn": today.isoformat(),
                                    "scheduled_at": cycle.scheduled_at.isoformat(),
                                    "cutoff_date_la": cutoff.isoformat(),
                                },
                            },
                            occurred_at=current.finished_at,
                            actor_ref="worker",
                        )
                    )
                    if error:
                        repo.record_business_anomaly(
                            run_id=run_id,
                            account=ACCOUNT,
                            interface_key=INTERFACE_KEY,
                            business_date=cutoff,
                            error_code=error,
                            details=grades,
                            subject_key="listing-grade-coverage",
                        )
                    session.commit()
            finally:
                for key in reversed(held):
                    lock_connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                lock_connection.commit()
    except Exception as exc:
        service.session.rollback()
        failed = service.repository.get_run_for_update(run_id)
        if failed is not None and failed.status == "running":
            code = str(exc)
            if (
                not code.startswith("LISTING_")
                or not code.replace("_", "").isalnum()
                or len(code) > 128
            ):
                code = "LISTING_CALCULATION_FAILED"
            service._fail(failed, code)
        else:
            service.session.rollback()


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", required=True)
    parser.parse_args()
    assert_write_target()
    if not flags_ready(get_settings()):
        raise SystemExit("LISTING_TASK_FLAGS_DISABLED")
    with get_session_factory()() as session:
        if session.execute(text("SHOW transaction_read_only")).scalar_one() != "off":
            raise SystemExit("LISTING_DB_READ_ONLY")
        run_id = bootstrap(session)
        session.commit()
    print("LISTING_TASK_REGISTERED=YES")
    print("INITIAL_RUN=" + (str(run_id) if run_id else "ALREADY_REGISTERED"))
    # The existing integration scheduler recovers the durable queued initial run.


if __name__ == "__main__":
    main()
