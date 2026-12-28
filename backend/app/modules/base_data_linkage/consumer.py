"""Staged history consumer. Activation is intentionally NOT wired yet."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.dispatch import Processor
from app.modules.base_data_linkage.history import expand_intent

RefreshDay = Callable[[Session, str, date], None]
RefreshCurrent = Callable[[Session, str], None]
PlanProducts = Callable[[Session, q.Claim], int]
RefreshProduct = Callable[[Session, str, UUID], None]


def refresh_operating_day(session: Session, account: str, day: date) -> None:
    """Reuse V4, not the retired runner. Caller owns lease and transaction.

    This adapter is staged until the actual-WFS gate, concurrent writer fence,
    non-cost reconciliation and isolated PostgreSQL acceptance are complete.
    """
    from app.modules.base_data_linkage.replay_guard import (
        assert_profit_rollup,
        assert_protected_daily,
    )
    from app.modules.integration_sync.data_pages_business_rules_v4 import DataPagesRealSyncRunner
    from app.modules.integration_sync.data_pages_mart_invariants import snapshot_automatic_marts
    from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

    lock_sem_mart(session, account, day)
    before = snapshot_automatic_marts(session, account, day)
    runner = DataPagesRealSyncRunner(
        session=session,
        client=None,
        source_account_ref=account,
        business_date=day,
        page_size=100,
        campaign_type="SP",
        max_advertisers=20,
    )
    runner._refresh_daily_sales_mart(expected_day=day)
    runner._refresh_order_profit_mart()
    after = snapshot_automatic_marts(session, account, day)
    assert_protected_daily(before.daily.rows, after.daily.rows)
    from app.modules.base_data_linkage.replay_guard import check_wfs
    from app.modules.integration_sync.wfs_rebuild_guard import frozen_rates
    from app.modules.warehouse_wfs.operating_rates import period_rates

    rates = (
        period_rates(session, account, day)
        if q.release_policy.allow_wfs_period_write()
        else frozen_rates(before.daily.rows)
    )
    check_wfs(before.daily.rows, after.daily.rows, rates)
    assert_profit_rollup(after.daily.rows, after.order_profit.rows)


def refresh_current_listing(session: Session, account: str) -> None:
    """Refresh the existing provider-tag projection only, not business decisions."""
    from app.modules.integration_sync.listing_product_tags_sync import refresh_listing_product_tags

    refresh_listing_product_tags(session, account)


def staged_processor(
    *,
    operating: RefreshDay,
    listing: RefreshCurrent,
    plan_products: PlanProducts,
    product: RefreshProduct,
) -> Processor:
    """Require all three actual consumers; never treat missing work as success.

    Dependency injection allows isolated tests without configuring a database.
    No default production activation path is exposed by this function.
    """

    def process(session: Session, claim: q.Claim, payload: dict[str, object]) -> bool:
        if payload.get("source_account_ref") != claim.source_account_ref:
            raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
        if claim.queue == "intent":
            return expand_intent(session, claim, payload)
        if claim.queue != "work":
            raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
        account = claim.source_account_ref
        kind, scope = payload.get("target_kind"), payload.get("scope_key")
        if kind == "operating_day" and isinstance(scope, str):
            day = date.fromisoformat(scope)
            if day.isoformat() != scope:
                raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
            if day > datetime.now(ZoneInfo("America/Los_Angeles")).date():
                raise ValueError("BASE_LINKAGE_FUTURE_BUSINESS_DAY")
            operating(session, account, day)
        elif kind == "listing_current" and scope == "current":
            listing(session, account)
        elif kind == "product_current" and scope == "current":
            plan_products(session, claim)
        elif kind == "product_current" and isinstance(scope, str):
            try:
                identity_id = UUID(scope)
            except ValueError:
                raise ValueError("BASE_LINKAGE_SCOPE_INVALID") from None
            if str(identity_id) != scope:
                raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
            product(session, account, identity_id)
        else:
            raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
        return True

    return process


def refresh_current_product(session: Session, account: str, identity_id: UUID) -> None:
    from app.modules.base_data_linkage.product_current import refresh_product_current

    refresh_product_current(session, account, identity_id)


def build_staged_processor() -> Processor:
    """All work types have adapters; publication gate remains closed."""
    from app.modules.base_data_linkage.scoped import process

    return process
