"""Task-center handoff. Celery must never wait for a Windows desktop."""

from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import AppEnvironment, get_settings
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    utc_now,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.schemas import SyncRunRead

from .schemas import HANDLER, KEY, PATH, REF, STORE


def local() -> bool:
    return get_settings().app_env in (AppEnvironment.LOCAL, AppEnvironment.TEST)


def register(session: Session) -> None:
    if not local():
        raise RuntimeError("Local pilot only")
    repo = IntegrationSyncRepository(session)
    interface = repo.get_interface_by_key("walmart", KEY)
    if not interface:
        interface = IntegrationInterface(
            id=uuid4(),
            provider="walmart",
            interface_key=KEY,
            method="POST",
            display_name=f"沃尔玛 ADS 账单同步 · {STORE}",
            endpoint_path=PATH,
            request_kind="offset_page",
            handler_key=HANDLER,
            contract_version="v1",
            outbound_enabled=True,
        )
        session.add(interface)
        session.flush()
    if not repo.get_config_by_scope(interface.id, REF):
        session.add(
            IntegrationSyncConfig(
                interface_id=interface.id,
                source_account_ref=REF,
                page_size=500,
                max_pages=1,
                max_attempts=1,
                is_enabled=False,
                schedule_enabled=False,
            )
        )
    session.commit()


def event(session: Session, run: IntegrationSyncRun, code: str, status: str) -> None:
    repo = IntegrationSyncRepository(session)
    session.add(
        IntegrationSyncRunEvent(
            run_id=run.id,
            sequence_no=repo.next_event_sequence(run.id),
            event_type="ads_billing",
            from_status=run.status,
            to_status=status,
            message_code=code,
            actor_ref="ads-billing-pilot" if run.source_account_ref == REF else "ads-device",
        )
    )
    run.status = status
    session.flush()


def prepare(session: Session, run: IntegrationSyncRun, interface: IntegrationInterface) -> None:
    if session.scalar(
        text("SELECT 1 FROM gov_ads_billing_attempts WHERE run_id=:id"), {"id": run.id}
    ):
        return
    if run.source_account_ref.startswith("ads:"):
        from .daily import prepare_daily

        prepare_daily(session, run, interface)
        return
    cfg = IntegrationSyncRepository(session).get_config_by_scope(interface.id, REF)
    if not (
        local()
        and cfg
        and cfg.is_enabled
        and interface.outbound_enabled
        and interface.handler_key == HANDLER
        and interface.endpoint_path == PATH
        and run.source_account_ref == REF
        and run.trigger_type in ("manual", "schedule", "retry")
    ):
        run.error_code = "ADS_INVALID_SCOPE"
        run.finished_at = utc_now()
        event(session, run, run.error_code, "failed")
    else:
        now = utc_now()
        end = now.astimezone(ZoneInfo("America/Los_Angeles")).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        run.window_start = end - timedelta(days=365)
        run.window_end = end
        created = session.scalar(
            text("""
            INSERT INTO gov_ads_billing_attempts(run_id,stage,expires_at)
            VALUES (:id,'waiting',:expires) ON CONFLICT DO NOTHING RETURNING run_id
        """),
            dict(id=run.id, expires=now + timedelta(hours=2)),
        )
        if created:
            event(session, run, "ADS_WAITING_FOR_WINDOWS", "queued")
    session.commit()


def attach_billing_progress(session: Session, runs: list[SyncRunRead]) -> None:
    """Annotate only runs already filtered by the task center's data permissions."""
    from .progress import attach_daily

    attach_daily(session, runs)
    visible = {r.id: r for r in runs if r.interface_key == KEY and r.source_account_ref == REF}
    if not visible or not local():
        return
    for row in session.execute(
        text("""
        SELECT run_id, stage, receipt->>'lines' AS line_count
        FROM gov_ads_billing_attempts WHERE run_id=ANY(:ids)
    """),
        dict(ids=list(visible)),
    ):
        run = visible[row.run_id]
        if run.status == "succeeded":
            run.ads_billing_progress = f"{run.records_seen} 张 / {row.line_count} 行"
        elif run.status in ("queued", "running"):
            run.ads_billing_progress = {
                "waiting": "等待专机领取",
                "collecting": "专机采集中",
                "received": "已接收，核账中",
            }.get(row.stage)
