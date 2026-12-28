"""Staged product projection repair from authoritative current SKU evidence.

No provider calls or commits. The caller must own the task/queue leases.
The shared operating-write fence and PostgreSQL acceptance precede activation.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.fx_rates.reader import load_usd_cny_rates, usd_cny_rate_for
from app.modules.product_management.models import (
    ProductManagementPricingCurrent,
    ProductPricingRecalculationRun,
)
from app.modules.product_management.service import ProductManagementService
from app.modules.products.models import Product
from app.modules.sku_detail.calculations import SnapshotValues, calculate_sku_profile
from app.modules.sku_detail.models import (
    LingxingSkuIdentity,
    LingxingSkuProductInfoSnapshot,
    SkuBaseProfileCurrent,
)
from app.modules.sku_detail.repository import SkuDetailRepository

PROFILE_VERSION = "v2"
ACTOR = "system:base-data-linkage"
LA = ZoneInfo("America/Los_Angeles")


@dataclass(frozen=True, slots=True)
class ProductRefreshResult:
    profiles_updated: int
    profiles_unchanged: int
    without_detail: int
    pricing_updated: int
    pricing_incomplete: int
    without_pricing_rule: int


def assert_source_identity(identity, current, snapshot) -> None:
    """Never take a profile value from another identity, account or snapshot."""
    if snapshot is None or (
        current.identity_id != identity.id
        or current.provider != identity.provider
        or current.source_account_ref != identity.source_account_ref
        or current.lingxing_sku_id != identity.lingxing_sku_id
        or snapshot.id != current.source_snapshot_id
        or snapshot.identity_id != identity.id
        or snapshot.source_account_ref != identity.source_account_ref
        or snapshot.provider != identity.provider
        or snapshot.lingxing_sku_id != identity.lingxing_sku_id
        or snapshot.source_run_id != current.source_run_id
        or snapshot.business_hash != current.business_hash
        or snapshot.source_observed_at != current.source_observed_at
    ):
        raise ValueError("BASE_LINKAGE_SOURCE_INCOMPLETE")
    # Verify the calculation inputs, not only the copied snapshot hash.
    if any(
        getattr(snapshot, field) != getattr(current, field)
        for field in SnapshotValues.__annotations__
    ):
        raise ValueError("BASE_LINKAGE_SOURCE_INCOMPLETE")


def profile_values(identity, current, snapshot) -> dict[str, object]:
    assert_source_identity(identity, current, snapshot)
    return {
        **asdict(calculate_sku_profile(current)),
        "identity_id": identity.id,
        "provider": identity.provider,
        "source_account_ref": identity.source_account_ref,
        "lingxing_sku_id": identity.lingxing_sku_id,
        "source_run_id": current.source_run_id,
        "source_snapshot_id": current.source_snapshot_id,
        "calc_version": PROFILE_VERSION,
    }


def profile_changed(profile, values: dict[str, object]) -> bool:
    return profile is None or any(getattr(profile, key) != val for key, val in values.items())


def _scoped_identity(session: Session, account: str, identity_id: UUID):
    identity = session.scalar(
        select(LingxingSkuIdentity)
        .where(
            LingxingSkuIdentity.id == identity_id,
            LingxingSkuIdentity.source_account_ref == account,
            LingxingSkuIdentity.provider == "lingxing",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if identity is None:
        raise ValueError("BASE_LINKAGE_PRODUCT_IDENTITY_MISSING")
    return identity


def refresh_product_current(
    session: Session, account: str, identity_id: UUID
) -> ProductRefreshResult:
    """Rebuild exactly one identity and configured cache without inventing rules.

    Existing unconfigured or orphaned caches are explicit blockers rather than
    silently displaying stale values. No cache is created for an unmapped SKU.
    """
    if not account or account != account.strip():
        raise ValueError("BASE_LINKAGE_ACCOUNT_SCOPE_INVALID")
    if not isinstance(identity_id, UUID):
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    scoped_identity = _scoped_identity(session, account, identity_id)
    repo = SkuDetailRepository(session)
    service = ProductManagementService(session)
    now = datetime.now(UTC)
    day = now.astimezone(LA).date()
    rule = service.repository.get_effective_rule(now, account)
    fx = usd_cny_rate_for(load_usd_cny_rates(session), day) if rule is not None else None
    if fx is not None and (not fx.is_finite() or fx <= 0):
        raise ValueError("BASE_LINKAGE_SOURCE_INCOMPLETE")
    run = None
    if rule is not None:
        run_id = uuid4()
        run = ProductPricingRecalculationRun(
            id=run_id,
            principal_ref=ACTOR,
            actor_ref=ACTOR,
            source_account_ref=account,
            request_digest=hashlib.sha256(run_id.bytes).hexdigest(),
            request_id=str(run_id),
            action="recalculate_pricing",
            page_key="product_management",
            capability="products:pricing:recalculate",
            mode="execute",
            status="running",
            scope="selected",
            selected_count=1,
            matched_count=0,
            eligible_count=0,
            affected_count=0,
            skipped_count=0,
            failed_count=0,
            pricing_rule_version_id=rule.id,
            idempotency_key=str(run_id),
            created_at=now,
            started_at=now,
        )
        session.add(run)
        session.flush()
    profiles_updated = profiles_unchanged = without_detail = 0
    pricing_updated = pricing_incomplete = without_pricing_rule = 0
    for identity in (scoped_identity,):
        current = repo.get_current(identity.id)
        profile = repo.get_profile(identity.id)
        cache = session.scalar(
            select(ProductManagementPricingCurrent)
            .where(ProductManagementPricingCurrent.identity_id == identity.id)
            .with_for_update()
        )
        if current is not None:
            snapshot = session.get(LingxingSkuProductInfoSnapshot, current.source_snapshot_id)
            values = profile_values(identity, current, snapshot)
            if profile_changed(profile, values):
                values.update(calculated_at=now, updated_at=now)
                if profile is None:
                    profile = SkuBaseProfileCurrent(id=uuid4(), created_at=now, **values)
                    session.add(profile)
                else:
                    # Existing row identity is checked before overwriting it.
                    if (
                        profile.identity_id != identity.id
                        or profile.source_account_ref != account
                        or profile.lingxing_sku_id != identity.lingxing_sku_id
                        or profile.provider != identity.provider
                    ):
                        raise ValueError("BASE_LINKAGE_SOURCE_INCOMPLETE")
                    repo.update_record(profile, values)
                profiles_updated += 1
            else:
                profiles_unchanged += 1
        else:
            if profile is not None or cache is not None:
                raise ValueError("BASE_LINKAGE_SOURCE_INCOMPLETE")
            without_detail += 1
        mapped = (
            identity.is_active
            and identity.mapping_status == "confirmed"
            and identity.product_id is not None
            and identity.mapping_evidence_ref
        )
        product = session.get(Product, identity.product_id) if mapped else None
        if not mapped or product is None or product.deleted_at is not None:
            if cache is not None:
                raise ValueError("BASE_LINKAGE_STALE_PRICING_MAPPING")
            continue
        if current is None:
            continue
        if rule is None or run is None:
            if cache is not None:
                raise ValueError("BASE_LINKAGE_STALE_PRICING_RULE")
            without_pricing_rule += 1
            continue
        # Use the established pricing engine; the effective monthly FX is
        # supplied as calculation input, never written back to the rule.
        override = replace(service._calculation_rule(rule), usd_cny_rate=fx)
        failed = service._recalculate_one(
            (identity, product, current, profile, cache, None, None),
            rule,
            pricing_effective_at=now,
            business_month=day.month,
            run_id=run.id,
            idempotency_key=run.idempotency_key,
            reason="base_data_linkage_current",
            actor_ref=ACTOR,
            calculation_rule_override=override,
        )
        pricing_updated += 1
        pricing_incomplete += failed
        session.flush()
    if run is not None:
        run.matched_count = pricing_updated
        run.eligible_count = pricing_updated
        run.affected_count = pricing_updated - pricing_incomplete
        run.failed_count = pricing_incomplete
        run.status = (
            "partial" if pricing_incomplete else "succeeded" if pricing_updated else "no_items"
        )
        run.finished_at = datetime.now(UTC)
    session.flush()
    return ProductRefreshResult(
        profiles_updated,
        profiles_unchanged,
        without_detail,
        pricing_updated,
        pricing_incomplete,
        without_pricing_rule,
    )
