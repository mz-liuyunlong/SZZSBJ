"""SKU-scoped sales specifications. Writes are insert-only, including races."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.integrations.walmart.remote_dispatch import REMOTE_COLLECTION_STORES
from app.modules.data_pages.models import WalmartListingDimension as Listing
from app.modules.product_management.models import ProductSalesSpec as Spec
from app.modules.products.models import Product
from app.modules.sku_detail.models import LingxingSkuIdentity as Identity
from app.modules.sku_detail.models import LingxingSkuProductInfoCurrent as Info


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Target:
    identity: UUID
    account: str
    sku: str
    name: str
    listings: tuple[tuple[str, str, str, str], ...]


def targets(session, account, only=None, *, lock=False):
    """Resolve all store mappings before filtering, so ambiguous pairs never qualify."""
    owners = defaultdict(set)
    links = defaultdict(set)
    query = select(
        Listing.store_name, Listing.msku, Listing.local_sku, Listing.item_id, Listing.gtin
    ).where(Listing.source_account_ref == account)
    if only is not None:
        relevant = select(Listing.msku).where(
            Listing.source_account_ref == account, Listing.local_sku.in_(list(only))
        )
        query = query.where(Listing.msku.in_(relevant))
    for store, msku, sku, item_id, gtin in session.execute(
        query.with_for_update(read=True) if lock else query
    ):
        code = (store or "")[:6]
        if code in REMOTE_COLLECTION_STORES and msku and sku:
            owners[code, msku].add(sku)
            links[sku].add((code, msku, item_id, gtin or ""))
    query = (
        select(Identity.id, Identity.lingxing_sku_code, Info.product_name, Product.sku)
        .join(Info, Info.identity_id == Identity.id)
        .outerjoin(Product, Product.id == Identity.product_id)
        .where(
            Identity.source_account_ref == account,
            Identity.is_active.is_(True),
            Product.deleted_at.is_(None),
        )
    )
    if only is not None:
        query = query.where(Identity.lingxing_sku_code.in_(list(only)))
    if lock:
        query = query.with_for_update(of=[Identity, Info])
    grouped = defaultdict(list)
    for identity, sku, name, product_sku in session.execute(query):
        grouped[sku].append((identity, name, product_sku))
    protected = set(session.scalars(select(Spec.sku).where(Spec.source_account_ref == account)))
    blocked = set(
        session.scalars(select(Spec.identity_id).where(Spec.source_account_ref == account))
    )
    result = {}
    for sku, items in grouped.items():
        if len(items) != 1 or sku in protected or not links[sku]:
            continue
        identity, name, product_sku = items[0]
        if identity in blocked or not name or product_sku not in (None, sku):
            continue
        if any(owners[link[:2]] != {sku} for link in links[sku]):
            continue
        result[sku] = Target(identity, account, sku, name, tuple(sorted(links[sku])))
    return result


def publish(session, account, plan, batch, actor, reason):
    if not plan:
        return 0
    live = targets(session, account, plan, lock=True)
    values = []
    for sku, (target, fields, origin, evidence) in plan.items():
        if live.get(sku) != target or not fields:
            continue
        display = "；".join(f"{key} {value}" for key, value in fields.items())
        values.append(
            dict(
                identity_id=target.identity,
                source_account_ref=account,
                sku=sku,
                value=display,
                original_value=display,
                origin=origin,
                evidence=evidence,
                batch_id=batch,
                actor=actor,
                reason=reason,
            )
        )
    if not values:
        return 0
    return len(
        session.scalars(
            insert(Spec).values(values).on_conflict_do_nothing().returning(Spec.identity_id)
        ).all()
    )
