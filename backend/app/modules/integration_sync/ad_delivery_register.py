"""Explicit, transactional registration. Preview never opens the database."""

from sqlalchemy import text

from .ad_campaign_data import SOURCE, InvalidReport
from .ad_delivery_contract import ACCOUNT, SPECS, matches_contract
from .models import IntegrationInterface, IntegrationSyncConfig, RawRetentionPolicy, utc_now
from .repository import IntegrationSyncRepository
from .scheduler import next_cron_instant


def register(db, enable_directory=False):
    db.execute(text("SET LOCAL lock_timeout='3s'"))
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('ads:delivery:register',0))"))
    repo = IntegrationSyncRepository(db)
    template = repo.get_retention_policy("lingxing-data-pages-walmart-ad-item-sp-list-v1")
    if not template:
        raise InvalidReport("missing raw policy")
    for key, spec in SPECS.items():
        directory = spec.dimension == ACCOUNT
        i = repo.get_interface_by_key("lingxing", key)
        if i is None:
            i = IntegrationInterface(
                provider="lingxing",
                interface_key=key,
                display_name=spec.title,
                method="POST",
                endpoint_path=spec.path,
                request_kind="offset_page",
                handler_key=spec.handler,
                contract_version="v1",
                outbound_enabled=True,
            )
            db.add(i)
            db.flush()
        elif directory and enable_directory:
            i.outbound_enabled = True
        if not matches_contract(i, SOURCE):
            raise InvalidReport("disabled or conflicting interface")
        policy = repo.get_retention_policy_by_key(spec.policy)
        if policy is None:
            policy = RawRetentionPolicy(
                policy_key=spec.policy,
                provider="lingxing",
                interface_key=key,
                hot_retention_days=template.hot_retention_days,
                archive_after_days=template.archive_after_days,
                delete_after_days=template.delete_after_days,
                archive_required=template.archive_required,
                legal_hold=template.legal_hold,
                is_active=True,
            )
            db.add(policy)
            db.flush()
        if not policy.is_active or policy.provider != "lingxing" or policy.interface_key != key:
            raise InvalidReport("invalid retention policy")
        cfg = repo.get_config_by_scope(i.id, SOURCE)
        if cfg:
            if cfg.retention_policy_id != policy.id:
                raise InvalidReport("policy mismatch")
            if not (
                directory and enable_directory and not cfg.is_enabled and not cfg.schedule_enabled
            ):
                continue
            if cfg.schedule_cron:
                raise InvalidReport("existing directory schedule")
        else:
            cfg = IntegrationSyncConfig(
                interface_id=i.id,
                source_account_ref=SOURCE,
                retention_policy_id=policy.id,
                page_size=100 if directory else 200,
                max_pages=1000,
                max_attempts=3,
            )
            db.add(cfg)
        cfg.is_enabled = cfg.schedule_enabled = True
        cfg.schedule_cron = spec.cron
        cfg.schedule_timezone = "UTC"
        cfg.next_run_at = next_cron_instant(spec.cron, utc_now())
        db.flush()
