"""Global create-only publisher on the existing task-center lease.

Never retry an ambiguous POST. A durable claim is committed before sending;
subsequent runs reconcile that claim in its original store.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.db.session import get_session_factory
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRunWorkItem,
)
from app.modules.integration_sync.scheduler import next_cron_instant

from .auto_publish_gateway import RECHECK_BATCH_SIZE, CreateRejected, PublishGateway
from .auto_publish_policy import SITE_BRANDS, make_plan, product_payload, valid_item_id
from .auto_publish_repository import (
    LOCK,
    PENDING,
    assert_fresh_sources,
    claim_recovery_attempt,
    fail,
    get_claim,
    get_claims,
    ingest_verified,
    load_mappings,
    load_policy,
    load_sources,
    load_stores,
    reserve,
    review,
    transition,
    verified_product,
)
from .models import biz_woo_publish_settings as settings
from .task_center import allowed_write_target

PROVIDER = "woocommerce"
INTERFACE_KEY = "woocommerceAutoPublish"
HANDLER_KEY = "woocommerce.products.auto_publish.v1"
ACCOUNT = "system:woo-auto-publish"
ENDPOINT = "/wp-json/wc/v3/products"
CRON = "0 6 * * *"
REVIEW_CODES = {
    "IDENTITY_REVIEW",
    "PRICE_CONFLICT",
    "PRICE_MISSING",
    "TITLE_OR_IMAGE_MISSING",
    "RETAIL_PRICE_INVALID",
    "EXISTING_UNPUBLISHED",
}


def is_publish_interface(interface):
    return (
        interface is not None
        and interface.provider == PROVIDER
        and interface.interface_key == INTERFACE_KEY
        and interface.method == "POST"
        and interface.endpoint_path == ENDPOINT
        and interface.handler_key == HANDLER_KEY
        and interface.request_kind == "offset_page"
    )


def bootstrap(session):
    """First registration enables daily scheduling and +2 pricing. Later calls preserve changes."""
    allowed_write_target()
    now = datetime.now(UTC)
    session.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtextextended('woo-publish-rules', 0))")
    )
    it, ct = IntegrationInterface.__table__, IntegrationSyncConfig.__table__
    session.execute(
        insert(it)
        .values(
            id=uuid4(),
            provider=PROVIDER,
            interface_key=INTERFACE_KEY,
            display_name="WooCommerce商品自动上架",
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
        sa.select(IntegrationInterface).where(
            IntegrationInterface.provider == PROVIDER,
            IntegrationInterface.interface_key == INTERFACE_KEY,
        )
    )
    if not is_publish_interface(interface):
        fail("WOO_PUBLISH_TASK_CONTRACT_INVALID")
    created = session.execute(
        insert(ct)
        .values(
            id=uuid4(),
            interface_id=interface.id,
            source_account_ref=ACCOUNT,
            is_enabled=True,
            schedule_enabled=True,
            schedule_cron=CRON,
            schedule_timezone="UTC",
            next_run_at=next_cron_instant(CRON, now),
            max_attempts=3,
        )
        .on_conflict_do_nothing(index_elements=[ct.c.interface_id, ct.c.source_account_ref])
        .returning(ct.c.id)
    ).scalar_one_or_none()
    if created is not None:
        current = (
            session.execute(sa.select(settings).where(settings.c.is_current))
            .mappings()
            .one_or_none()
        )
        version = (session.scalar(sa.select(sa.func.max(settings.c.rule_version))) or 0) + 1
        values = {
            "listing_status": "active",
            "price_mode": "fixed",
            "price_markup": 2,
            "auto_publish_enabled": True,
            "retry_enabled": True,
            "retry_limit": 3,
            "currency_code": "USD",
            "stock_quantity": None,
            "submission_interval_days": current["submission_interval_days"] if current else 60,
        }
        session.execute(settings.update().where(settings.c.is_current).values(is_current=False))
        session.execute(
            settings.insert().values(
                id=uuid4(),
                rule_version=version,
                is_current=True,
                updated_by="woo-auto-publish-bootstrap",
                **values,
            )
        )
    return created is not None


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", required=True)
    parser.parse_args()
    with get_session_factory()() as session:
        created = bootstrap(session)
        session.commit()
    print("WOO_AUTO_PUBLISH_TASK_CREATED=" + ("YES" if created else "NO"))


def _exact(gateway, item_id):
    found = gateway.lookup(item_id)
    if any(row.get("sku") != item_id for row in found):
        fail("WOO_PUBLISH_SKU_QUERY_UNVERIFIED")
    if len(found) > 1:
        fail("WOO_PUBLISH_IDENTITY_CONFLICT")
    return found[0] if found else None


def recheck_batch(gateways, remote, item_ids):
    """Bounded global lookup per batch, after the complete eight-site scan.

    The official publisher holds a global lock and durable item claims.
    External/manual creation must not be used concurrently.
    """
    wanted = set(item_ids)
    if set(gateways) != set(SITE_BRANDS) or set(remote) != set(SITE_BRANDS):
        fail("WOO_GLOBAL_SCAN_INCOMPLETE")
    found = set()
    for host, gateway in gateways.items():
        controls = sorted(
            {row.sku for row in remote[host] if valid_item_id(row.sku) and row.sku not in wanted}
        )[:2]
        if len(controls) != 2:
            # Empty/small sites cannot supply controls; use full readback.
            refreshed = gateway.inventory({})
            for row in refreshed:
                found.update(({row.sku} | set(row.evidence_ids)) & wanted)
        else:
            found.update(gateway.lookup_batch(wanted, controls))
    return found


def _recover(session, gateways, stores, claim, actor, guard):
    host = next((h for h, v in stores.items() if v[0] == claim["target_store_id"]), None)
    if host is None:
        fail("WOO_PUBLISH_TARGET_STORE_UNAVAILABLE")
    gateway = gateways[host]
    try:
        product_id = claim.get("woo_product_id")
        if product_id is None:
            found = _exact(gateway, claim["item_id"])
            product_id = found["id"] if found else None
        # SKU lookup is intentionally not used as complete product evidence.
        item = gateway.product(product_id) if product_id else None
    except Exception:
        session.rollback()
        guard()
        transition(
            session,
            claim["item_id"],
            "UNKNOWN" if not claim.get("woo_product_id") else "SYNC_PENDING",
            "WOO_PUBLISH_READBACK_FAILED",
        )
        session.commit()
        return False
    if not item or not verified_product(item, claim):
        guard()
        transition(
            session,
            claim["item_id"],
            "UNKNOWN" if not claim.get("woo_product_id") else "SYNC_PENDING",
            "WOO_PUBLISH_READBACK_UNVERIFIED",
        )
        session.commit()
        return False
    product_id = item["id"]
    guard()
    transition(session, claim["item_id"], "REMOTE_VERIFIED", product_id=product_id)
    session.commit()
    try:
        guard()
        ingest_verified(session, {**claim, "woo_product_id": product_id}, item, actor)
        session.commit()
        return True
    except Exception:
        session.rollback()
        guard()
        transition(
            session,
            claim["item_id"],
            "SYNC_PENDING",
            "WOO_PUBLISH_LOCAL_SYNC_FAILED",
            product_id=product_id,
        )
        session.commit()
        return False


def require_exclusive_publish_channel():
    # An operator attestation, not a lock on the remote WordPress admin.
    if os.environ.get("WOO_EXCLUSIVE_PUBLISH_CHANNEL_CONFIRMED", "").lower() != "true":
        fail("WOO_EXCLUSIVE_CHANNEL_NOT_CONFIRMED")


def submit_reserved(session, gateways, stores, gateway, item_id, payload, actor, guard):
    """Send a single committed claim, then reconcile without re-POST."""
    claim = get_claim(session, item_id)
    if claim["state"] != "SUBMITTING":
        fail("WOO_PUBLISH_CLAIM_NOT_SUBMITTING")
    guard()
    require_exclusive_publish_channel()
    # Never send twice, even on timeout. The claim is already committed.
    rejection = None
    try:
        gateway.create_once(payload)
    except CreateRejected as exc:
        rejection = exc.code
    except Exception:
        # A transport failure or unrecognized response is not proof of rejection.
        pass
    claim = get_claim(session, item_id)
    if rejection is not None:
        # A recognized validation error can be retried only if a successful
        # exact lookup confirms absence. Any lookup failure remains unknown.
        try:
            absent = _exact(gateway, item_id) is None
        except Exception:
            absent = False
        if absent:
            guard()
            transition(session, item_id, "REJECTED", rejection)
            session.commit()
            ok = False
        else:
            rejection = None
            ok = _recover(session, gateways, stores, claim, actor, guard)
    else:
        ok = _recover(session, gateways, stores, claim, actor, guard)
    return ok, rejection


def execute_publish(service, run):
    """Use task-center run and work items, plus a separate global advisory lock."""
    run_id = run.id
    session = service.session
    actor = run.requested_by or "woo-auto-publish-worker"

    def heartbeat():
        service._heartbeat_data_pages_lock(run_id)

    def guard():
        service._guard_managed_commit(run_id)

    try:
        allowed_write_target()
        if run.source_account_ref != ACCOUNT or run.trigger_type not in (
            "schedule",
            "manual",
            "retry",
        ):
            fail("WOO_PUBLISH_TRIGGER_INVALID")
        with session.get_bind().connect() as conn:
            locked = conn.scalar(
                sa.text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"), {"key": LOCK}
            )
            conn.commit()
            if not locked:
                fail("WOO_PUBLISH_ALREADY_RUNNING")
            try:
                _process(service, run, session, actor, heartbeat, guard)
            finally:
                session.rollback()
                conn.execute(
                    sa.text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"), {"key": LOCK}
                )
                conn.commit()
    except Exception as exc:
        session.rollback()
        failed = service.repository.get_run_for_update(run_id)
        if failed is not None and failed.status == "running":
            code = getattr(exc, "code", None) or (
                str(exc)
                if isinstance(exc, ValueError) and str(exc).startswith("WOO_")
                else "WOO_PUBLISH_EXECUTION_FAILED"
            )
            service._fail(failed, str(code)[:128])


def _process(service, run, session, actor, heartbeat, guard):
    run_id = run.id
    version, policy = load_policy(session)
    if not policy.enabled:
        guard()
        run.status, run.finished_at = "succeeded", datetime.now(UTC)
        service._event(run_id, "running", "succeeded", "WOO_PUBLISH_DISABLED")
        session.commit()
        return
    sources = load_sources(session)
    stores = load_stores(session)
    mappings = load_mappings(session, stores)
    claims = get_claims(session)
    session.commit()
    gateways = {
        host: PublishGateway(
            host,
            values[1],
            values[2],
            heartbeat,
            retries=policy.retry_limit if policy.retry_enabled else 0,
        )
        for host, values in stores.items()
    }
    failed = False
    # Pending remote claims are reconciled independently of fresh listing inputs.
    for item_id, claim in claims.items():
        if claim["state"] in PENDING:
            heartbeat()
            manual = run.trigger_type in ("manual", "retry")
            if not manual and not policy.retry_enabled:
                failed = True
                continue
            guard()
            if not claim_recovery_attempt(session, item_id, policy.retry_limit, manual=manual):
                session.rollback()
                failed = True
                continue
            session.commit()
            if not _recover(session, gateways, stores, claim, actor, guard):
                failed = True
    require_exclusive_publish_channel()
    assert_fresh_sources(session, sources)
    session.commit()
    remote = {host: gateway.inventory(mappings[host]) for host, gateway in gateways.items()}
    # Existing mappings even when upstream disappeared must block recreation.
    protected = set(claims)
    for mapping in mappings.values():
        for ids in mapping.values():
            protected.update(ids)
    plans = make_plan(sources, remote, policy, frozenset(protected))
    terms = {}
    ordinal = 0
    ready_ids = [plan.item_id for plan in plans if plan.status == "READY"]
    next_batch = 0
    batch_found = set()
    for plan in plans:
        heartbeat()
        if plan.status in REVIEW_CODES:
            review(session, plan.item_id, plan.status, run_id, version)
            guard()
            session.commit()
            continue
        if plan.status != "READY":
            continue
        # Any rule change invalidates the frozen plan. No stale pricing or off-switch bypass.
        current_version, current_policy = load_policy(session)
        config = service.repository.get_config(run.config_id, frozenset({ACCOUNT}))
        if (
            current_version != version
            or not current_policy.enabled
            or config is None
            or not config.is_enabled
        ):
            fail("WOO_PUBLISH_RULE_CHANGED")
        assert plan.site is not None
        gateway = gateways[plan.site]
        # One global recheck per 50 candidates, then one exact target-site
        # lookup before each POST. No eight-site fanout per individual item.
        if next_batch < len(ready_ids) and plan.item_id == ready_ids[next_batch]:
            batch_ids = ready_ids[next_batch : next_batch + RECHECK_BATCH_SIZE]
            batch_found = recheck_batch(gateways, remote, batch_ids)
            next_batch += len(batch_ids)
        if plan.item_id in batch_found or _exact(gateway, plan.item_id) is not None:
            review(session, plan.item_id, "IDENTITY_REVIEW", run_id, version)
            guard()
            session.commit()
            continue
        if plan.site not in terms:
            terms[plan.site] = gateway.terms()
        payload = product_payload(plan, *terms[plan.site])
        ordinal += 1
        work = IntegrationSyncRunWorkItem(
            id=uuid4(),
            run_id=run_id,
            ordinal=ordinal,
            request_kind="offset_page",
            scope_key=plan.item_id,
            status="running",
            attempt_count=1,
            offset_value=0,
            length_value=1,
            request_safe_params={"item_id": plan.item_id, "site": plan.site},
            started_at=datetime.now(UTC),
        )
        session.add(work)
        run.work_items_total += 1
        run.records_seen += 1
        guard()
        if not reserve(
            session,
            plan,
            stores[plan.site][0],
            payload,
            run_id,
            version,
            policy,
            manual=run.trigger_type in ("manual", "retry"),
        ):
            session.rollback()
            continue
        session.commit()
        ok, rejection = submit_reserved(
            session, gateways, stores, gateway, plan.item_id, payload, actor, guard
        )
        work.status = "succeeded" if ok else "failed"
        work.finished_at = datetime.now(UTC)
        work.response_count = int(ok)
        if ok:
            run.work_items_succeeded += 1
            run.records_written += 1
        else:
            work.error_code = rejection or "WOO_PUBLISH_PENDING_RECONCILIATION"
            run.work_items_failed += 1
            failed = True
        guard()
        session.commit()
    guard()
    if failed:
        service._fail(run, "WOO_PUBLISH_PARTIAL")
    else:
        run.status, run.finished_at = "succeeded", datetime.now(UTC)
        service._event(run_id, "running", "succeeded", "SYNC_RUN_SUCCEEDED")
        session.commit()


if __name__ == "__main__":
    main()
