"""Per-site create-only publisher on the existing task-center lease.

Never retry an ambiguous POST. A durable claim is committed before sending;
subsequent runs reconcile that claim in its original store.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

import sqlalchemy as sa
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.dialects.postgresql import insert

from app.db.session import get_session_factory
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRunWorkItem,
)
from app.modules.integration_sync.scheduler import next_cron_instant
from app.modules.woocommerce_config.service import WooCommerceConfigError

from .auto_publish_gateway import (
    RECHECK_BATCH_SIZE,
    CreateRejected,
    PublishGateway,
    PublishLeaseError,
)
from .auto_publish_images import IMAGE_REJECTIONS, repair_candidates
from .auto_publish_policy import make_plan, product_payload, valid_item_id
from .auto_publish_repository import (
    LOCK,
    PENDING,
    assert_fresh_sources,
    assert_store_enabled,
    begin_submission,
    claim_recovery_attempt,
    fail,
    get_claim,
    get_claims,
    ingest_verified,
    load_mappings,
    load_policy,
    load_sources,
    load_stores,
    prepare_image_retry,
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
# Bound a large backfill below the existing six-hour worker hard limit.
PUBLISH_BUDGET_SECONDS = 4 * 60 * 60
logger = logging.getLogger(__name__)

REVIEW_CODES = {
    "IDENTITY_REVIEW",
    "PRICE_CONFLICT",
    "PRICE_MISSING",
    "TITLE_OR_IMAGE_MISSING",
    "RETAIL_PRICE_INVALID",
    "EXISTING_UNPUBLISHED",
    "EXISTING_MULTIPLE",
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


def recheck_site_batch(gateway, products, item_ids, mapping):
    """Check a bounded batch on its destination, using positive controls."""
    wanted = set(item_ids)
    if not wanted or len(wanted) > RECHECK_BATCH_SIZE:
        fail("WOO_BATCH_SKU_QUERY_INVALID")
    controls = sorted(
        {row.sku for row in products if valid_item_id(row.sku) and row.sku not in wanted}
    )[:2]
    if len(controls) != 2:
        # Small sites require a complete fresh readback, including mapped evidence.
        found = set()
        for row in gateway.inventory(mapping):
            found.update(({row.sku} | set(row.evidence_ids)) & wanted)
        return found
    return gateway.lookup_batch(wanted, controls)


def _recover(session, gateways, stores, claim, actor, guard):
    store_id = claim["target_store_id"]
    item_id = claim["item_id"]
    host = next((h for h, v in stores.items() if v[0] == store_id), None)
    if host is None:
        fail("WOO_PUBLISH_TARGET_STORE_UNAVAILABLE")
    gateway = gateways[host]
    try:
        product_id = claim.get("woo_product_id")
        if product_id is None:
            found = _exact(gateway, item_id)
            product_id = found["id"] if found else None
        # A lookup alone does not prove the complete remote product.
        item = gateway.product(product_id) if product_id else None
    except (PublishLeaseError, SoftTimeLimitExceeded):
        raise
    except Exception:
        session.rollback()
        guard()
        transition(
            session,
            item_id,
            store_id,
            "UNKNOWN" if not claim.get("woo_product_id") else "SYNC_PENDING",
            "WOO_PUBLISH_READBACK_FAILED",
        )
        session.commit()
        return False
    if not item or not verified_product(item, claim):
        # Absence today is not proof that an earlier ambiguous POST never ran.
        guard()
        transition(
            session,
            item_id,
            store_id,
            "UNKNOWN" if not claim.get("woo_product_id") else "SYNC_PENDING",
            "WOO_PUBLISH_READBACK_UNVERIFIED",
        )
        session.commit()
        return False
    product_id = item["id"]
    guard()
    transition(session, item_id, store_id, "REMOTE_VERIFIED", product_id=product_id)
    session.commit()
    try:
        guard()
        ingest_verified(session, {**claim, "woo_product_id": product_id}, item, actor)
        session.commit()
        return True
    except (PublishLeaseError, SoftTimeLimitExceeded):
        raise
    except Exception:
        session.rollback()
        guard()
        transition(
            session,
            item_id,
            store_id,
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


def submit_reserved(
    session,
    gateways,
    stores,
    gateway,
    item_id,
    store_id,
    payload,
    actor,
    guard,
    *,
    retry_images=None,
    work=None,
):
    """Commit the sending checkpoint and release the lease before the HTTP call."""
    require_exclusive_publish_channel()
    sending = False

    def checkpoint():
        nonlocal sending
        # All local gates, including the gateway heartbeat, have passed.
        # Release the lease before transport; no HTTP while holding a row lock.
        guard()
        begin_submission(session, item_id, store_id, payload)
        if work is not None:
            work.attempt_count += 1
        session.commit()
        sending = True

    rejection = None
    try:
        outgoing = payload
        if retry_images is not None:
            outgoing = {**payload, "images": [{"src": url} for url in retry_images]}
        gateway.create_once(outgoing, before_send=checkpoint)
    except (PublishLeaseError, SoftTimeLimitExceeded):
        raise
    except Exception as exc:
        if not sending:
            # No request started. Keep PREPARED retryable, without charging an attempt.
            raise
        if isinstance(exc, CreateRejected):
            rejection = exc.code
        # Other transport failures are ambiguous. Reconcile, never replay.
    claim = get_claim(session, item_id, store_id)
    session.commit()
    if rejection is not None:
        try:
            absent = _exact(gateway, item_id) is None
        except (PublishLeaseError, SoftTimeLimitExceeded):
            raise
        except Exception:
            absent = False
        if absent:
            guard()
            transition(session, item_id, store_id, "REJECTED", rejection)
            session.commit()
            return False, rejection
    return _recover(session, gateways, stores, claim, actor, guard), None


def _repair_rejected_images(
    session, gateways, stores, gateway, plan, store_id, payload, actor, guard, policy, work, result
):
    def send(images=None):
        return submit_reserved(
            session,
            gateways,
            stores,
            gateway,
            plan.item_id,
            store_id,
            payload,
            actor,
            guard,
            retry_images=images,
            work=work,
        )

    ok, rejection = result
    # Only submit_reserved can confirm a definitive REST rejection AND absence.
    if (
        ok
        or rejection not in IMAGE_REJECTIONS
        or not policy.retry_enabled
        or not policy.retry_limit
    ):
        return ok, rejection
    claim = get_claim(session, plan.item_id, store_id)
    session.commit()
    if claim["state"] != "REJECTED" or claim["attempt_count"] > policy.retry_limit:
        return False, rejection

    def check_absent():
        try:
            if _exact(gateway, plan.item_id) is not None:
                return "WOO_IMAGE_RETRY_EXISTING"
        except Exception as exc:
            if _global_failure(exc) or _publish_error_code(exc) == "WOO_PUBLISH_BACKLOG_REMAINING":
                raise
            return "WOO_IMAGE_RETRY_LOOKUP_FAILED"
        return None

    if reason := check_absent():
        return False, reason
    variants = repair_candidates(
        plan.listing.images, [image["src"] for image in payload["images"]], gateway.heartbeat
    )
    if not variants:
        return False, "WOO_NO_VALID_REPAIR_IMAGE"
    for images in variants:
        # Validation takes time. Recheck even though the original request was rejected.
        if reason := check_absent():
            return False, reason
        guard()
        if not prepare_image_retry(
            session, plan.item_id, store_id, payload, work.run_id, policy.retry_limit
        ):
            session.rollback()
            break
        session.commit()
        ok, rejection = send(images)
        if ok or rejection not in IMAGE_REJECTIONS:
            break
    return ok, rejection


def _publish_error_code(exc):
    if isinstance(exc, SoftTimeLimitExceeded):
        return "SYNC_EXECUTION_TIMEOUT"
    sqlstate = getattr(getattr(exc, "orig", exc), "sqlstate", None)
    if sqlstate in ("55P03", "57014", "40P01"):
        return "WOO_PUBLISH_DB_LOCK_TIMEOUT"
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.startswith(("WOO_", "SYNC_")):
        return code[:128]
    if isinstance(exc, ValueError) and str(exc).startswith("WOO_"):
        return str(exc)[:128]
    if str(exc) == "SYNC_LOCK_LEASE_LOST":
        return "SYNC_LOCK_LEASE_LOST"
    return "WOO_PUBLISH_EXECUTION_FAILED"


def execute_publish(service, run):
    """Use the existing task-center lease and the global publisher advisory lock."""
    run_id = run.id
    session = service.session
    actor = run.requested_by or "woo-auto-publish-worker"

    def heartbeat():
        try:
            service._heartbeat_data_pages_lock(run_id, lock_timeout_ms=5000)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            raise PublishLeaseError(_publish_error_code(exc), 409) from None

    def guard():
        # Limit row-lock waits for this task only; leave other sync handlers alone.
        try:
            with session.no_autoflush:
                session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
                service._guard_managed_commit(run_id)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            raise PublishLeaseError(_publish_error_code(exc), 409) from None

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
        code = _publish_error_code(exc)
        logger.warning(
            "woo_publish_failed run_id=%s code=%s error_type=%s",
            run_id,
            code,
            type(exc).__name__,
        )
        session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
        failed = service.repository.get_run_for_update(run_id)
        if failed is not None and failed.status == "running":
            service._fail(failed, code)
        else:
            session.rollback()


def _assert_current_rules(service, session, config_id, version):
    current_version, current_policy = load_policy(session)
    # A long-lived worker session may still cache the config from run startup.
    with session.no_autoflush:
        config = service.repository.get_config(config_id, frozenset({ACCOUNT}))
        if config is not None:
            session.refresh(config, attribute_names=["is_enabled"])
    if (
        current_version != version
        or not current_policy.enabled
        or config is None
        or not config.is_enabled
    ):
        fail("WOO_PUBLISH_RULE_CHANGED")


def _global_failure(exc):
    """Only local row errors can safely resume after a database rollback."""
    if isinstance(exc, (PublishLeaseError, SoftTimeLimitExceeded, MemoryError)):
        return True
    if isinstance(exc, sa.exc.SQLAlchemyError):
        state = getattr(getattr(exc, "orig", None), "sqlstate", None)
        return getattr(exc, "connection_invalidated", False) or (
            state not in {"55P03", "40P01"}
            and not isinstance(exc, (sa.exc.IntegrityError, sa.exc.DataError))
        )
    code = _publish_error_code(exc)
    return code.startswith("SYNC_") or code in {
        "WOO_PUBLISH_RULE_CHANGED",
        "WOO_EXCLUSIVE_CHANNEL_NOT_CONFIRMED",
        "WOO_ENCRYPTION_KEY_UNAVAILABLE",
    }


def _process(service, run, session, actor, heartbeat, guard):
    run_id = run.id
    config_id = run.config_id
    deadline = monotonic() + PUBLISH_BUDGET_SECONDS
    version, policy = load_policy(session)
    if not policy.enabled:
        guard()
        run.status, run.finished_at = "succeeded", datetime.now(UTC)
        service._event(run_id, "running", "succeeded", "WOO_PUBLISH_DISABLED")
        session.commit()
        return
    sources = load_sources(session)
    require_exclusive_publish_channel()
    assert_fresh_sources(session, sources)
    errors = {}
    stores = load_stores(session, errors=errors)
    mappings = load_mappings(session, stores)
    claims = get_claims(session)
    session.commit()

    def report(host, code):
        guard()
        service._event(
            run_id,
            "running",
            "running",
            "WOO_PUBLISH_SITE_FAILED",
            {"site": host, "error_code": code},
        )
        session.commit()

    for host, code in errors.items():
        report(host, code)
    if not stores:
        fail("WOO_PUBLISH_NO_ELIGIBLE_SITE")

    from .auto_publish_policy import SITE_BRANDS, extra_site

    failed = bool(errors)
    for index, host in enumerate(sorted(stores)):
        # Share remaining time so a slow destination cannot consume the whole run.
        now = monotonic()
        site_deadline = now + (deadline - now) / (len(stores) - index)
        try:
            _assert_current_rules(service, session, config_id, version)
            assert_store_enabled(session, host, stores[host][0])
            session.commit()
            # Authorize the extra verified origin only inside this site's execution.
            token = extra_site.set(host if host not in SITE_BRANDS else None)
            try:
                ok = _process_site(
                    service,
                    run,
                    session,
                    actor,
                    heartbeat,
                    guard,
                    host,
                    stores,
                    mappings[host],
                    claims,
                    sources,
                    version,
                    policy,
                    site_deadline,
                )
            finally:
                extra_site.reset(token)
            if not ok:
                failed = True
                report(host, "WOO_PUBLISH_PARTIAL")
        except Exception as exc:
            if _global_failure(exc):
                raise
            code = _publish_error_code(exc)
            session.rollback()
            failed = True
            report(host, code)
    guard()
    if failed:
        service._fail(run, "WOO_PUBLISH_PARTIAL")
    else:
        run.status, run.finished_at = "succeeded", datetime.now(UTC)
        service._event(run_id, "running", "succeeded", "SYNC_RUN_SUCCEEDED")
        session.commit()


def _process_site(
    service,
    run,
    session,
    actor,
    heartbeat,
    guard,
    host,
    stores,
    mapping,
    claims,
    sources,
    version,
    policy,
    deadline,
):
    run_id = run.id
    config_id = run.config_id
    manual = run.trigger_type in ("manual", "retry")
    store_id, key, secret = stores[host]

    def check_time():
        if monotonic() >= deadline:
            fail("WOO_PUBLISH_BACKLOG_REMAINING")

    def site_heartbeat():
        check_time()
        heartbeat()

    def check_write():
        require_exclusive_publish_channel()
        _assert_current_rules(service, session, config_id, version)
        assert_store_enabled(session, host, store_id)
        session.commit()
        check_time()

    gateway = PublishGateway(
        host, key, secret, site_heartbeat, retries=policy.retry_limit if policy.retry_enabled else 0
    )
    gateway.before_write = check_write
    gateways = {host: gateway}
    failed = False
    # Recover uncertain claims against their own sites, never by sending again.
    for (owner, item_id), claim in claims.items():
        if owner != store_id or claim["state"] not in PENDING:
            continue
        site_heartbeat()
        if not manual and not policy.retry_enabled:
            failed = True
            continue
        guard()
        if not claim_recovery_attempt(
            session, item_id, store_id, policy.retry_limit, manual=manual
        ):
            session.rollback()
            failed = True
            continue
        session.commit()
        if not _recover(session, gateways, stores, claim, actor, guard):
            failed = True
    products = gateway.inventory(mapping)
    protected = {(host, item) for owner, item in claims if owner == store_id}
    for ids in mapping.values():
        protected.update((host, item) for item in ids)
    plans = make_plan(
        sources, {host: products}, policy, frozenset(protected), expected_sites=frozenset({host})
    )
    guard()
    service._event(
        run_id,
        "running",
        "running",
        "WOO_PUBLISH_SITE_PLAN",
        {"site": host, "site_pair_counts": dict(Counter(plan.status for plan in plans))},
    )
    session.commit()
    terms = None
    ready_ids = [plan.item_id for plan in plans if plan.status == "READY"]
    offset = 0
    batch_found: set[str] = set()

    repairs = []

    def publish_item(plan):
        nonlocal terms
        if plan.status in REVIEW_CODES:
            guard()
            review(session, plan.item_id, store_id, plan.status, run_id, version)
            session.commit()
            return
        if plan.item_id in batch_found or _exact(gateway, plan.item_id) is not None:
            guard()
            review(session, plan.item_id, store_id, "IDENTITY_REVIEW", run_id, version)
            session.commit()
            return
        if terms is None:
            check_write()
            terms = gateway.terms()
        payload = product_payload(plan, *terms)
        # The remote checks can take time: repeat the switch/version gate.
        _assert_current_rules(service, session, config_id, version)
        assert_store_enabled(session, host, store_id)
        work = IntegrationSyncRunWorkItem(
            id=uuid4(),
            run_id=run_id,
            ordinal=run.work_items_total + 1,
            request_kind="offset_page",
            scope_key=f"{plan.site}:{plan.item_id}",
            status="running",
            attempt_count=0,
            offset_value=0,
            length_value=1,
            request_safe_params={"item_id": plan.item_id, "site": plan.site},
            started_at=datetime.now(UTC),
        )
        guard()
        if not reserve(session, plan, store_id, payload, run_id, version, policy, manual=manual):
            session.rollback()
            return
        session.add(work)
        run.work_items_total += 1
        run.records_seen += 1
        session.commit()
        result = submit_reserved(
            session,
            gateways,
            stores,
            gateway,
            plan.item_id,
            store_id,
            payload,
            actor,
            guard,
            work=work,
        )
        if result[1] in IMAGE_REJECTIONS and policy.retry_enabled and policy.retry_limit:
            # Give normal creates priority; no image downloads in the first pass.
            repairs.append((plan, work, result))
            return
        finish(work, result)

    def repair_item(plan, work, result):
        check_write()
        result = _repair_rejected_images(
            session,
            gateways,
            stores,
            gateway,
            plan,
            store_id,
            product_payload(plan, *terms),
            actor,
            guard,
            policy,
            work,
            result,
        )
        finish(work, result)

    def finish(work, result):
        nonlocal failed
        ok, rejection = result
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

    def isolated(action, plan, *args):
        nonlocal failed
        try:
            action(plan, *args)
        except Exception as exc:
            code = _publish_error_code(exc)
            if _global_failure(exc) or (
                isinstance(exc, WooCommerceConfigError)
                and code not in {"WOO_PUBLISH_IDENTITY_CONFLICT", "WOO_PUBLISH_CLAIM_LOST"}
            ):
                raise
            # A single bad item or locked claim must not starve later items.
            session.rollback()
            failed = True
            guard()
            service._event(
                run_id,
                "running",
                "running",
                "WOO_PUBLISH_ITEM_FAILED",
                {"site": host, "item_id": plan.item_id, "error_code": code},
            )
            session.commit()

    for plan in plans:
        if plan.status not in REVIEW_CODES and plan.status != "READY":
            continue
        check_time()
        if plan.status == "READY":
            _assert_current_rules(service, session, config_id, version)
            session.commit()
            # A failed batch cannot authorize any create in that batch.
            if offset < len(ready_ids) and plan.item_id == ready_ids[offset]:
                batch_ids = ready_ids[offset : offset + RECHECK_BATCH_SIZE]
                batch_found = recheck_site_batch(gateway, products, batch_ids, mapping)
                offset += len(batch_ids)
        isolated(publish_item, plan)
    for plan, work, result in repairs:
        check_time()
        isolated(repair_item, plan, work, result)
    return not failed


if __name__ == "__main__":
    main()
