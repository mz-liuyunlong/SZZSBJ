"""Task-center SP snapshots. Only the existing primary Lingxing credential is supported."""

import logging
import time
from contextlib import contextmanager
from datetime import timedelta
from zoneinfo import ZoneInfo

import httpx
from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import text

from app.core.config import get_settings
from app.integrations.lingxing.query_sign import build_query_auth_params
from app.integrations.lingxing.token_manager import get_shared_lingxing_token_manager
from app.modules.integration_sync.ad_campaign_data import (
    HANDLER,
    KEY,
    MAX_ATTEMPTS,
    PATH,
    POLICY,
    RETRY_SECONDS,
    SIZE,
    SOURCE,
    InvalidReport,
    publish,
    read_pages,
    transient,
)
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    RawRetentionPolicy,
    utc_now,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.scheduler import next_cron_instant

CRON = "15 1,16 * * *"  # 09:15 and 00:15 Asia/Shanghai.


def matches(interface, source):
    return (
        source == SOURCE
        and interface.provider == "lingxing"
        and interface.interface_key == KEY
        and interface.handler_key == HANDLER
        and interface.endpoint_path == PATH
        and interface.method == "POST"
        and interface.outbound_enabled
        and interface.request_kind == "offset_page"
        and interface.contract_version == "v1"
    )


def register(db):
    """Create once. Never reactivate disabled settings or replace a retention policy."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('ads:sp:register',0))"))
    repo = IntegrationSyncRepository(db)
    interface = repo.get_interface_by_key("lingxing", KEY)
    if interface is None:
        interface = IntegrationInterface(
            provider="lingxing",
            interface_key=KEY,
            display_name="SP 广告活动同步",
            method="POST",
            endpoint_path=PATH,
            request_kind="offset_page",
            handler_key=HANDLER,
            contract_version="v1",
            outbound_enabled=True,
        )
        db.add(interface)
        db.flush()
    if not matches(interface, SOURCE):
        raise InvalidReport("campaign interface disabled or conflicting")
    policy = repo.get_retention_policy_by_key(POLICY)
    if policy is None:
        template = repo.get_retention_policy("lingxing-data-pages-walmart-ad-item-sp-list-v1")
        if template is None:
            raise InvalidReport("missing SP retention policy")
        policy = RawRetentionPolicy(
            policy_key=POLICY,
            provider="lingxing",
            interface_key=KEY,
            hot_retention_days=template.hot_retention_days,
            archive_after_days=template.archive_after_days,
            delete_after_days=template.delete_after_days,
            archive_required=template.archive_required,
            legal_hold=template.legal_hold,
            is_active=True,
        )
        db.add(policy)
        db.flush()
    if not policy.is_active or policy.provider != "lingxing" or policy.interface_key != KEY:
        raise InvalidReport("invalid retention policy")
    config = repo.get_config_by_scope(interface.id, SOURCE)
    if config is not None:
        if config.retention_policy_id != policy.id:
            raise InvalidReport("retention policy mismatch")
        return "EXISTING_CONFIG_PRESERVED"
    db.add(
        IntegrationSyncConfig(
            interface_id=interface.id,
            source_account_ref=SOURCE,
            retention_policy_id=policy.id,
            is_enabled=True,
            schedule_enabled=True,
            schedule_cron=CRON,
            schedule_timezone="UTC",
            next_run_at=next_cron_instant(CRON, utc_now()),
            page_size=SIZE,
            max_pages=200,
            max_attempts=3,
        )
    )
    db.flush()
    return "CREATED"


def active(db):
    repo = IntegrationSyncRepository(db)
    interface = repo.get_interface_by_key("lingxing", KEY)
    if not interface or not matches(interface, SOURCE):
        return None
    cfg = repo.get_config_by_scope(interface.id, SOURCE)
    policy = repo.get_retention_policy(POLICY)
    if (
        cfg
        and cfg.is_enabled
        and policy
        and policy.id == cfg.retention_policy_id
        and policy.provider == "lingxing"
        and policy.interface_key == KEY
    ):
        return cfg
    return None


def allowed(s):
    return (
        s.lingxing_enable_real_calls
        and not s.lingxing_dry_run
        and s.data_pages_real_sync_authorized
        and s.lingxing_allow_structured_write
        and s.lingxing_allow_raw_write
        and s.lingxing_enable_token_requests
        and s.lingxing_save_raw
        and not s.lingxing_allow_full_sync
        and s.lingxing_app_id
        and s.lingxing_base_url
    )


@contextmanager
def campaign_client(s):
    # The signed URL must never reach HTTP access logs. Restore logging for unrelated jobs.
    logger = logging.getLogger("httpx")
    previous = logger.level
    try:
        if logger.isEnabledFor(logging.INFO):
            logger.setLevel(logging.WARNING)
        with httpx.Client(
            base_url=s.lingxing_base_url,
            timeout=s.lingxing_timeout_ms / 1000,
            follow_redirects=False,
        ) as client:
            yield client
    finally:
        logger.setLevel(previous)


def request(client, manager, s, body, attempts, heartbeat):
    for attempt in range(attempts):
        heartbeat()
        time.sleep(min(2**attempt, 8))
        params = build_query_auth_params(
            body, access_token=manager.get_access_token(), app_id=s.lingxing_app_id
        )
        try:
            response = client.post(PATH, json=body, params=params)
        except httpx.TransportError:
            continue
        if response.status_code in {429, 500, 502, 503, 504}:
            continue
        if not response.is_success or len(response.content) > s.lingxing_max_response_bytes:
            raise InvalidReport("provider HTTP error or size limit")
        return response.json()
    raise InvalidReport("provider retries exhausted")


def execute_campaign(service, run):
    db = service.session
    s = get_settings()
    cfg = active(db)
    if (
        not allowed(s)
        or not cfg
        or cfg.id != run.config_id
        or (run.trigger_type == "schedule" and not cfg.schedule_enabled)
    ):
        service._fail(run, "ADS_CAMPAIGN_DISABLED")
        return
    size, limit, attempts = cfg.page_size or SIZE, cfg.max_pages or 200, cfg.max_attempts
    accounts = db.scalars(
        text("""SELECT DISTINCT advertiser_id FROM dim_walmart_advertisers
        WHERE source_account_ref=:source ORDER BY 1"""),
        dict(source=SOURCE),
    ).all()
    if not accounts or not all(a and a.isdecimal() for a in accounts):
        service._fail(run, "ADS_CAMPAIGN_SCOPE_INVALID")
        return
    run_id = run.id
    day = utc_now().astimezone(ZoneInfo("America/Los_Angeles")).date() - timedelta(days=2)
    manager = get_shared_lingxing_token_manager(s)

    def heartbeat():
        service._renew_live_lease(run_id, commit=True)

    def fetch(body):
        return request(client, manager, s, body, attempts, heartbeat)

    failed = written = 0
    with campaign_client(s) as client:
        for aid in accounts:
            heartbeat()
            try:
                seen = utc_now()
                pages, rows = read_pages(fetch, aid, day, size, limit)
                # Reuse validated pages across retries. Other accounts commit independently.
                for attempt in range(MAX_ATTEMPTS):
                    try:
                        publish(db, aid, day, seen, pages, rows)
                        service._renew_live_lease(run_id, commit=False)
                        service._event(
                            run_id,
                            "running",
                            "running",
                            "ADS_CAMPAIGN_STORED" if rows else "ADS_CAMPAIGN_EMPTY",
                            {"advertiser_id": aid, "rows": len(rows), "pages": len(pages)},
                        )
                        db.commit()
                        written += len(rows)
                        break
                    except Exception as exc:
                        db.rollback()
                        if not transient(exc) or attempt + 1 == MAX_ATTEMPTS:
                            raise
                        time.sleep(RETRY_SECONDS)
                        heartbeat()
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                db.rollback()
                service._renew_live_lease(run_id, commit=False)
                failed += 1
                service._event(
                    run_id,
                    "running",
                    "running",
                    "ADS_CAMPAIGN_ACCOUNT_FAILED",
                    {"advertiser_id": aid, "error_type": type(exc).__name__},
                )
                db.commit()
    service._renew_live_lease(run_id, commit=False)
    run.records_seen = written
    run.records_written = written
    run.work_items_total = len(accounts)
    run.work_items_failed = failed
    run.work_items_succeeded = len(accounts) - failed
    if failed:
        service._fail(run, "ADS_CAMPAIGN_ACCOUNT_FAILED")
        return
    run.status = "succeeded"
    run.finished_at = utc_now()
    service._event(
        run_id,
        "running",
        "succeeded",
        "ADS_CAMPAIGN_COMPLETE",
        {"accounts": len(accounts), "rows": written},
    )
    db.commit()
