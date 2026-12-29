from collections import Counter, defaultdict
from datetime import UTC, datetime
from uuid import UUID

import sqlalchemy as sa
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.dialects.postgresql import insert

from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncConfig
from app.modules.woocommerce_products.auto_publish_repository import (
    assert_fresh_sources,
    load_sources,
)
from app.modules.woocommerce_products.task_center import allowed_write_target

from .client import Client, Fault, check
from .contracts import PREFIX, PUBLISH, matches
from .publish import aliases, candidates, identity, publish
from .schema_0161 import catalog, claims, stores


class Stop(Fault):
    pass


def reconcile(session, sid, products):
    now = datetime.now(UTC)
    rows = [dict(store_id=sid, gid=p["id"], snapshot=p, seen_at=now) for p in products]
    for i in range(0, len(rows), 100):
        stmt = insert(catalog).values(rows[i : i + 100])
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=["store_id", "gid"],
                set_=dict(snapshot=stmt.excluded.snapshot, seen_at=now),
            )
        )
    session.execute(stores.update().filter_by(id=sid).values(synced_at=now))


def process(session, run, sid, client, products, guard, *, preview=False):
    run_id = run.id
    sources = load_sources(session)
    if not preview:
        assert_fresh_sources(session, sources)
    stock = {
        (a, s, i): rank
        for a, s, i, rank in session.execute(
            sa.text("""
        SELECT source_account_ref,store_id,item_id,
        max(case when wfs_available_quantity>0 then 2 when available_quantity>0 then 1 else 0 end)
        FROM mart_listing_management_current GROUP BY 1,2,3""")
        )
    }
    existing = defaultdict(set)
    for p in products:
        for k in identity(p):
            existing[k].add(p["id"])
    prior = {
        r["item_id"]: r
        for r in session.execute(sa.select(claims).filter_by(store_id=sid)).mappings()
    }
    session.commit()
    counts = Counter()
    # A stock change can select a different item for the same SKU next time.
    # Protect submitted SKUs even before a new draft appears in the search index.
    reserved = set()
    for claim in prior.values():
        if claim["marker"]:
            reserved.update(aliases(claim["sku"]))
    # Keep historical identity evidence even if a product is renamed or removed.
    history = session.scalars(sa.select(catalog.c.snapshot).where(catalog.c.store_id == sid))
    for snapshot in history:
        reserved.update(identity(snapshot))
    session.commit()
    online = {p["id"] for p in products if p["status"] == "ACTIVE" and p["publishedOnPublication"]}

    # Count candidates once, including protected items, not each draft transition.
    seen = 0
    for plan, sku, watch, conflict in candidates(sources, stock):
        seen += 1
        item = plan.item_id
        old = prior.get(item)
        if old and old["state"] == "VERIFIED":
            reserved.update(watch)
            counts["protected"] += 1
            continue
        hits = set().union(*(existing[k] for k in watch))
        owned = old and old["marker"]
        if not owned and ((len(hits) == 1 and hits <= online) or (not hits and reserved & watch)):
            reserved.update(watch)
            counts["protected"] += 1
            if not preview and old and hits and old["state"] != "EXISTING":
                guard()
                session.execute(
                    claims.update()
                    .filter_by(store_id=sid, item_id=item)
                    .values(state="EXISTING", run_id=run_id, updated_at=datetime.now(UTC))
                )
                session.commit()
            continue
        reserved.update(watch)
        conflict = conflict or (bool(hits) and not owned)
        if preview:
            reason = "IDENTITY_REVIEW" if conflict else plan.status
            counts["resume" if owned else reason] += 1
            continue

        def save(
            state,
            marker=None,
            gid=None,
            *,
            snapshot=None,
            item=item,
            sku=sku,
            price=plan.retail,
            seen=seen,
        ):
            guard()
            updates = dict(state=state, run_id=run_id, updated_at=datetime.now(UTC))
            if marker:
                updates.update(marker=marker, gid=gid, sku=sku, price=price)
            stmt = insert(claims).values(store_id=sid, item_id=item, **updates)
            session.execute(
                stmt.on_conflict_do_update(index_elements=["store_id", "item_id"], set_=updates)
            )
            if snapshot:
                stamp = session.scalar(sa.select(stores.c.synced_at).filter_by(id=sid))
                stmt = insert(catalog).values(
                    store_id=sid, gid=snapshot["id"], snapshot=snapshot, seen_at=stamp
                )
                session.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["store_id", "gid"],
                        set_=dict(snapshot=stmt.excluded.snapshot, seen_at=stamp),
                    )
                )
            # Persist progress atomically with the claim, even if the next item stops.
            run.records_seen = seen
            if state == "VERIFIED":
                run.records_written = counts["verified"] + 1
            session.commit()

        try:
            check(not conflict and len(hits) <= 1, "IDENTITY_REVIEW")
            check(plan.status == "READY", plan.status)
            publish(client, plan, sku, watch, old, save)
            counts["verified"] += 1
        except sa.exc.IntegrityError:
            session.rollback()
            save("IDENTITY_REVIEW")
            counts["review"] += 1
            counts["IDENTITY_REVIEW"] += 1
        except (Stop, SoftTimeLimitExceeded, sa.exc.SQLAlchemyError):
            raise
        except Exception as exc:
            session.rollback()
            reason = str(exc) if isinstance(exc, Fault) else "SHOPIFY_ITEM_ERROR"
            save(reason)
            counts["review"] += 1
            counts[reason] += 1
    if not preview:
        run.records_seen = seen
    return dict(counts)


def perform(service, run, interface_id, sid):
    s = service.session
    run_id = run.id
    row = s.execute(sa.select(stores).filter_by(id=sid)).mappings().one()
    creating = run.interface_key == PUBLISH
    check(not creating or row["synced_at"], "SHOPIFY_FIRST_SYNC_REQUIRED")

    def guard():
        try:
            s.execute(sa.text("SET LOCAL lock_timeout='5s'"))
            service._guard_managed_commit(run_id)
            config = s.get(IntegrationSyncConfig, run.config_id, populate_existing=True)
            interface = s.get(IntegrationInterface, interface_id, populate_existing=True)
            if not (
                config
                and config.is_enabled
                and config.interface_id == interface_id
                and config.source_account_ref == PREFIX + str(sid)
                and interface
                and matches(interface)
                and interface.interface_key == run.interface_key
                and interface.outbound_enabled
                and s.scalar(
                    sa.select(stores.c.enabled).where(
                        stores.c.id == sid,
                        stores.c.version == row["version"],
                        stores.c.last_test_code == "OK",
                    )
                )
            ):
                raise Stop("SHOPIFY_DISABLED")
            s.commit()
        except (Stop, SoftTimeLimitExceeded):
            raise
        except Exception:
            raise Stop("SHOPIFY_LEASE_LOST") from None

    guard()
    client = Client(row, guard)
    check(all(row[k] == v for k, v in client.verify().items()), "SHOPIFY_IDENTITY_CHANGED")
    products = client.scan()
    guard()
    result = {"catalog": len(products)}
    if not creating:
        result.update(process(s, run, sid, client, products, guard, preview=True))
    service._guard_managed_commit(run_id)
    check(
        s.scalar(
            sa.select(stores.c.enabled).filter_by(id=sid, version=row["version"]).with_for_update()
        ),
        "SHOPIFY_DISABLED",
    )
    reconcile(s, sid, products)
    if not creating:
        # A sync upserts one snapshot per product, independent of variant count.
        run.records_seen = run.records_written = len(products)
    s.commit()
    if creating:
        result.update(process(s, run, sid, client, products, guard))
    guard()
    service._guard_managed_commit(run_id)
    if result.get("review") and not result.get("verified"):
        service._event(run_id, "running", "running", "SHOPIFY_REVIEW_REQUIRED", result)
        service._fail(run, "SHOPIFY_REVIEW_REQUIRED")
        return
    run.status, run.finished_at = "succeeded", datetime.now(UTC)
    service._event(run_id, "running", "succeeded", "SYNC_RUN_SUCCEEDED", result)
    s.commit()


def execute(service, run, interface_id):
    s = service.session
    run_id = run.id
    try:
        allowed_write_target()
        sid = UUID(run.source_account_ref.removeprefix(PREFIX))
        check(run.source_account_ref == PREFIX + str(sid), "SHOPIFY_ACCOUNT_INVALID")
        params = {"key": run.source_account_ref}
        with s.get_bind().connect() as conn:
            check(
                conn.scalar(
                    sa.text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"), params
                ),
                "SHOPIFY_BUSY",
            )
            conn.commit()
            try:
                perform(service, run, interface_id, sid)
            finally:
                conn.execute(sa.text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"), params)
                conn.commit()
    except Exception as exc:
        s.rollback()
        failed = service.repository.get_run_for_update(run_id)
        if failed and failed.status == "running":
            service._fail(failed, str(exc) if isinstance(exc, Fault) else "SHOPIFY_RUN_FAILED")
        else:
            s.rollback()
