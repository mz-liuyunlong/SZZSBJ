"""Persisted auto-publishing claims. A claim survives worker crashes and timeouts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.db.session import get_session_factory
from app.modules.data_pages.monitor_raw_fields import parse_monitor_raw_fields
from app.modules.woocommerce_config.models import WooCommerceStore
from app.modules.woocommerce_config.service import WooCommerceConfigError, _decrypt

from .auto_publish_images import IMAGE_REJECTIONS
from .auto_publish_policy import (
    BRAND,
    SITE_BRANDS,
    Listing,
    PublishPolicy,
    bindable,
    valid_image,
    valid_price,
)
from .catalog import normalize_product
from .models import (
    biz_woo_auto_publish_items as items,
)
from .models import (
    biz_woo_publish_settings as settings,
)
from .models import (
    dim_woocommerce_products as products,
)
from .models import (
    map_woocommerce_listing as links,
)
from .models import (
    raw_woocommerce_products as raw,
)

PENDING = ("SUBMITTING", "UNKNOWN", "REMOTE_VERIFIED", "SYNC_PENDING")
CLAIMED = (*PENDING, "SUCCEEDED")
LOCK = "woo-global-auto-publish"


def fail(code: str):
    raise WooCommerceConfigError(code, 409)


def load_policy(session):
    row = session.execute(sa.select(settings).where(settings.c.is_current)).mappings().one_or_none()
    if row is None:
        return 0, PublishPolicy()
    return row["rule_version"], PublishPolicy(
        enabled=bool(row["auto_publish_enabled"] and row["listing_status"] != "review"),
        price_mode=row["price_mode"],
        price_markup=row["price_markup"],
        retry_enabled=row["retry_enabled"],
        retry_limit=row["retry_limit"],
    )


def load_sources(session):
    """Listing mart owns price/identity; successful monitor evidence supplies images/features."""
    sql = sa.text("""
        SELECT m.source_account_ref, m.store_id, m.item_id, m.msku, m.local_sku,
               m.title AS mart_title, m.picture_url, m.sale_price_amount,
               m.sale_price_currency_code, o.title AS monitor_title,
               r.payload_json->'final_observation'->'parsed_result' AS parsed
        FROM mart_listing_management_current m
        LEFT JOIN mart_walmart_monitor_listing_current o
          ON (o.source_account_ref,o.store_id,o.item_id)
           = (m.source_account_ref,m.store_id,m.item_id)
        LEFT JOIN raw_walmart_monitor_events r ON r.id=o.source_raw_event_id
        ORDER BY m.source_account_ref,m.store_id,m.item_id
    """)
    result = []
    for r in session.execute(sql).mappings():
        fields = parse_monitor_raw_fields(r["parsed"])
        result.append(
            Listing(
                item_id=str(r["item_id"]),
                account_ref=r["source_account_ref"],
                store_id=r["store_id"],
                title=r["mart_title"] or r["monitor_title"] or "",
                price=r["sale_price_amount"],
                currency=r["sale_price_currency_code"],
                images=tuple(
                    dict.fromkeys(
                        url
                        for url in (r["picture_url"], *fields.image_urls)
                        if url and valid_image(url)
                    )
                ),
                features=fields.key_features,
                msku=r["msku"],
                local_sku=r["local_sku"],
                alternate_title=r["monitor_title"],
            )
        )
    return result


def assert_fresh_sources(session, rows, now=None):
    """Fail closed if any source account lacks a recent completed Listing sync.

    Scheduled jobs do not create from a stale or still-running Listing refresh.
    """
    now = now or datetime.now(UTC)
    accounts = {row.account_ref for row in rows}
    if not accounts:
        fail("WOO_SOURCE_EMPTY")
    for account in sorted(accounts):
        latest = (
            session.execute(
                sa.text("""
            SELECT status, finished_at FROM gov_integration_sync_runs
            WHERE provider='lingxing' AND interface_key='walmartListingList'
              AND source_account_ref=:account
            ORDER BY queued_at DESC, id DESC LIMIT 1
        """),
                {"account": account},
            )
            .mappings()
            .one_or_none()
        )
        if (
            not latest
            or latest["status"] != "succeeded"
            or latest["finished_at"] is None
            or latest["finished_at"] < now - timedelta(hours=24)
            or latest["finished_at"] > now
        ):
            fail("WOO_LISTING_SYNC_NOT_FRESH")


def load_stores(session, *, errors=None):
    """Only enabled, verified destinations. Never decrypt excluded credentials."""
    table = WooCommerceStore.__table__
    stores = {}
    seen = set()
    if errors is None:
        errors = {}
    for row in session.execute(sa.select(table)).mappings():
        host = row["store_url"].removeprefix("https://")
        if host not in SITE_BRANDS:
            if row.get("publish_brand") != BRAND or not bindable(host):
                continue
        if host in seen:
            stores.pop(host, None)
            errors[host] = "WOO_DUPLICATE_STORE"
            continue
        seen.add(host)
        if not row["enabled"]:
            continue
        if row["last_test_ok"] is not True:
            errors[host] = "WOO_STORE_NOT_VERIFIED"
            continue
        try:
            stores[host] = (
                row["id"],
                _decrypt(row["consumer_key_ciphertext"]),
                _decrypt(row["consumer_secret_ciphertext"]),
            )
        except (WooCommerceConfigError, UnicodeError) as exc:
            errors[host] = getattr(exc, "code", "WOO_CREDENTIAL_UNAVAILABLE")
    return stores


def assert_store_enabled(session, host, store_id):
    table = WooCommerceStore.__table__
    if not session.scalar(
        sa.select(table.c.enabled).where(
            table.c.id == store_id,
            table.c.store_url == "https://" + host,
            True if host in SITE_BRANDS else table.c.publish_brand == BRAND,
            table.c.last_test_ok.is_(True),
        )
    ):
        fail("WOO_STORE_NOT_VERIFIED")


def load_mappings(session, stores):
    by_id = {values[0]: host for host, values in stores.items()}
    mapping = {host: {} for host in stores}
    for row in session.execute(
        sa.select(links.c.woo_store_id, links.c.woo_product_id, links.c.source_item_id)
    ):
        if host := by_id.get(row.woo_store_id):
            mapping[host].setdefault(row.woo_product_id, set()).add(row.source_item_id)
    return mapping


def get_claims(session):
    return {
        (row["target_store_id"], row["item_id"]): dict(row)
        for row in session.execute(sa.select(items).where(items.c.state.in_(CLAIMED))).mappings()
    }


def review(session, item_id, store_id, code, run_id, version):
    """Review rows may be reconsidered automatically once source data becomes valid."""
    stmt = insert(items).values(
        item_id=item_id,
        target_store_id=store_id,
        state="REVIEW",
        error_code=code,
        run_id=run_id,
        rule_version=version,
        updated_at=datetime.now(UTC),
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[items.c.item_id, items.c.target_store_id],
            set_={
                k: stmt.excluded[k]
                for k in ("state", "error_code", "run_id", "rule_version", "updated_at")
            },
            where=items.c.state == "REVIEW",
        )
    )


def _pair(item_id, store_id):
    return sa.and_(items.c.item_id == item_id, items.c.target_store_id == store_id)


def get_claim(session, item_id, store_id):
    return dict(session.execute(sa.select(items).where(_pair(item_id, store_id))).mappings().one())


def payload_fingerprint(payload):
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def reserve(session, decision, store_id, payload, run_id, version, policy=None, *, manual=False):
    """Reserve a site-specific PREPARED claim; no network write has started."""
    row = decision.listing
    assert row is not None
    fingerprint = payload_fingerprint(payload)
    policy = policy or PublishPolicy()
    stmt = insert(items).values(
        item_id=decision.item_id,
        state="PREPARED",
        target_store_id=store_id,
        attempt_count=0,
        recovery_count=0,
        payload_hash=fingerprint,
        source_account_ref=row.account_ref,
        source_store_id=row.store_id,
        source_price=row.price,
        retail_price=decision.retail,
        brand_id=payload["brands"][0]["id"],
        category_id=payload["categories"][0]["id"],
        run_id=run_id,
        rule_version=version,
        updated_at=datetime.now(UTC),
    )
    update = {
        k: stmt.excluded[k]
        for k in (
            "state",
            "target_store_id",
            "source_account_ref",
            "source_store_id",
            "source_price",
            "retail_price",
            "brand_id",
            "category_id",
            "run_id",
            "rule_version",
            "updated_at",
        )
    }
    update["error_code"] = None
    update["recovery_count"] = 0
    update["payload_hash"] = fingerprint
    update["attempt_count"] = sa.case(
        (items.c.payload_hash == fingerprint, items.c.attempt_count), else_=0
    )
    # Manual execution can explicitly retry a proven rejection; unknown never reopens.
    retry_allowed = sa.and_(
        items.c.state == "REJECTED",
        sa.or_(
            items.c.payload_hash.is_distinct_from(fingerprint),
            items.c.attempt_count < policy.retry_limit + 1,
        ),
        sa.true() if manual or policy.retry_enabled else sa.false(),
    )
    return (
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=[items.c.item_id, items.c.target_store_id],
                set_=update,
                where=sa.or_(items.c.state.in_(("REVIEW", "PREPARED")), retry_allowed),
            ).returning(items.c.item_id)
        ).scalar_one_or_none()
        is not None
    )


def prepare_image_retry(session, item_id, store_id, payload, run_id, retry_limit):
    """Reopen only this run's proven image rejection, preserving the original budget.

    Keep the source fingerprint across image variants. Otherwise a new image list
    resets attempt_count and the next daily run can retry forever.
    """
    result = session.execute(
        items.update()
        .where(
            _pair(item_id, store_id),
            items.c.run_id == run_id,
            items.c.state == "REJECTED",
            items.c.error_code.in_(IMAGE_REJECTIONS),
            items.c.woo_product_id.is_(None),
            items.c.payload_hash == payload_fingerprint(payload),
            items.c.attempt_count <= retry_limit,
        )
        .values(state="PREPARED", error_code=None, updated_at=datetime.now(UTC))
        .returning(items.c.item_id)
    )
    return result.scalar_one_or_none() is not None


def begin_submission(session, item_id, store_id, payload):
    """Only this committed checkpoint permits a POST; never replay SUBMITTING."""
    result = session.execute(
        items.update()
        .where(
            _pair(item_id, store_id),
            items.c.state == "PREPARED",
            items.c.payload_hash == payload_fingerprint(payload),
        )
        .values(
            state="SUBMITTING",
            attempt_count=items.c.attempt_count + 1,
            updated_at=datetime.now(UTC),
        )
        .returning(items.c.item_id)
    ).scalar_one_or_none()
    if result is None:
        fail("WOO_PUBLISH_CLAIM_LOST")


def claim_recovery_attempt(session, item_id, store_id, limit, *, manual=False):
    stmt = (
        items.update()
        .where(
            _pair(item_id, store_id),
            items.c.state.in_(PENDING),
            sa.true() if manual else items.c.recovery_count < limit,
        )
        .values(recovery_count=items.c.recovery_count + 1)
        .returning(items.c.item_id)
    )
    return session.execute(stmt).scalar_one_or_none() is not None


def transition(session, item_id, store_id, state, code=None, product_id=None):
    values = dict(state=state, error_code=code, updated_at=datetime.now(UTC))
    if product_id is not None:
        values["woo_product_id"] = product_id
    if state == "REJECTED":
        # Only an unverified submission can be classified as a definite rejection.
        allowed_states = ("SUBMITTING",)
    else:
        allowed_states = PENDING
    result = session.execute(
        items.update()
        .where(_pair(item_id, store_id), items.c.state.in_(allowed_states))
        .values(**values)
        .returning(items.c.item_id)
    ).scalar_one_or_none()
    if result is None:
        fail("WOO_PUBLISH_CLAIM_LOST")


def verified_product(item, claim):
    """Require exact identity, configured retail, one brand/category and buyable stock."""
    try:
        return (
            type(item["id"]) is int
            and item["id"] > 0
            and (claim.get("woo_product_id") is None or item["id"] == claim["woo_product_id"])
            and item["sku"] == claim["item_id"]
            and item["status"] == "publish"
            and item["stock_status"] == "instock"
            and item["purchasable"] is True
            and bool(item["images"])
            and valid_price(item["price"]) == claim["retail_price"]
            and valid_price(item["regular_price"]) == claim["retail_price"]
            and [x["id"] for x in item["brands"]] == [claim["brand_id"]]
            and [x["id"] for x in item["categories"]] == [claim["category_id"]]
        )
    except (KeyError, TypeError, ValueError):
        return False


def ingest_verified(session, claim, item, actor):
    """Publish verified product, source mapping and final claim in one transaction.

    Reuses the catalog normalization and timestamp guard. A local failure leaves
    the durable remote verification recoverable without another create call.
    """
    if not verified_product(item, claim):
        fail("WOO_PUBLISH_READBACK_MISMATCH")
    evidence, values = normalize_product(item, "USD")
    store_id = claim["target_store_id"]
    product_id = item["id"]
    lock = session.scalar(
        sa.text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": "woo-catalog:" + str(store_id)},
    )
    if not lock:
        fail("WOO_SYNC_ALREADY_RUNNING")
    digest = hashlib.sha256(
        json.dumps(
            evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    now = datetime.now(UTC)
    raw_id = uuid4()
    session.execute(
        raw.insert().values(
            id=raw_id,
            store_id=store_id,
            woo_product_id=product_id,
            sync_run_id=str(uuid4()),
            payload_hash=digest,
            raw_payload=evidence,
            source_modified_at=values["source_modified_at"],
            fetched_at=now,
        )
    )
    stmt = insert(products).values(
        id=uuid4(),
        store_id=store_id,
        raw_id=raw_id,
        last_synced_at=now,
        **values,
    )
    session.execute(
        stmt.on_conflict_do_update(
            constraint="uq_woo_dim_product",
            set_={
                key: stmt.excluded[key]
                for key in (*values, "raw_id", "last_synced_at")
                if key != "woo_product_id"
            },
            where=sa.or_(
                products.c.source_modified_at.is_(None),
                stmt.excluded.source_modified_at >= products.c.source_modified_at,
            ),
        )
    )
    actual = (
        session.execute(
            sa.select(products).where(
                products.c.store_id == store_id, products.c.woo_product_id == product_id
            )
        )
        .mappings()
        .one()
    )
    if actual["sku"] != claim["item_id"] or actual["publish_status"] != "publish":
        fail("WOO_PUBLISH_LOCAL_IDENTITY_MISMATCH")
    source = (
        claim["source_account_ref"],
        claim["source_store_id"],
        claim["item_id"],
    )
    stmt = insert(links).values(
        id=uuid4(),
        source_account_ref=source[0],
        source_store_id=source[1],
        source_item_id=source[2],
        woo_store_id=store_id,
        woo_product_id=product_id,
        match_method="publish_result",
        confirmed_by=actor,
        initial_raw_id=actual["raw_id"],
        initial_listing_price=claim["source_price"],
        initial_currency_code="USD",
    )
    session.execute(stmt.on_conflict_do_nothing(constraint="uq_woo_map_listing_site"))
    mapped = session.scalar(
        sa.select(links.c.woo_product_id).where(
            links.c.source_account_ref == source[0],
            links.c.source_store_id == source[1],
            links.c.source_item_id == source[2],
            links.c.woo_store_id == store_id,
        )
    )
    if mapped != product_id:
        fail("WOO_PUBLISH_LOCAL_LINK_CONFLICT")
    transition(session, claim["item_id"], store_id, "SUCCEEDED", product_id=product_id)


def read_records(page: int, page_size: int):
    with get_session_factory()() as session:
        table = WooCommerceStore.__table__
        total = session.scalar(sa.select(sa.func.count()).select_from(items))
        rows = (
            session.execute(
                sa.select(
                    items.c.claim_id,
                    items.c.item_id,
                    items.c.state,
                    items.c.retail_price,
                    items.c.error_code,
                    items.c.woo_product_id,
                    items.c.updated_at,
                    table.c.store_url,
                    items.c.attempt_count,
                    items.c.recovery_count,
                )
                .select_from(items.outerjoin(table, table.c.id == items.c.target_store_id))
                .order_by(items.c.updated_at.desc(), items.c.claim_id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            .mappings()
            .all()
        )
        return {"total": total, "items": [dict(row) for row in rows]}
