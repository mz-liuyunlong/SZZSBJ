"""B01 Listing snapshot reader for authorized, isolated automation preview only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.modules.automation.authorization import require_automation_access
from app.modules.automation.contracts import ContractError
from app.modules.data_pages.models import ListingManagementCurrentMart

LISTING_VIEW_PERMISSION = "page:products:listing-management:view"
MAX_PAGE = 500


def _valid_key(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 128 and value == value.strip()


@dataclass(frozen=True, slots=True)
class ListingSnapshot:
    # Identity is internal to evaluation and must never be rendered in a notification.
    store_id: str
    item_id: str
    listing_status: str | None
    wfs_available_quantity: Decimal | None
    calculated_at: datetime


@dataclass(frozen=True, slots=True)
class ListingSnapshotPage:
    rows: tuple[ListingSnapshot, ...]
    next_cursor: tuple[str, str] | None


def _authorized_account(session: Session, principal: Principal, account: str) -> None:
    require_automation_access(
        session=session,
        principal=principal,
        action="preview",
        source_permission_key=LISTING_VIEW_PERMISSION,
        source_account_ref=account,
    )


def _snapshot(row: object) -> ListingSnapshot:
    return ListingSnapshot(
        store_id=row.store_id,
        item_id=row.item_id,
        listing_status=row.listing_status,
        wfs_available_quantity=row.wfs_available_quantity,
        calculated_at=row.calculated_at,
    )


def scan_listing_snapshots(
    session: Session,
    *,
    principal: Principal,
    source_account_ref: str,
    limit: int = 100,
    after: tuple[str, str] | None = None,
) -> ListingSnapshotPage:
    """Read one bounded, keyset ordered page from the existing L9 MART.

    The caller owns the repeatable-read transaction and scan budget. This
    snapshot-only source has no change cursor and makes no completeness claim.
    """
    if (
        not _valid_key(source_account_ref)
        or type(limit) is not int
        or not 1 <= limit <= MAX_PAGE
        or (
            after is not None
            and (
                not isinstance(after, tuple)
                or len(after) != 2
                or any(not _valid_key(value) for value in after)
            )
        )
    ):
        raise ContractError("INVALID_LISTING_PAGE")
    _authorized_account(session, principal, source_account_ref)
    model = ListingManagementCurrentMart
    statement = select(
        model.store_id,
        model.item_id,
        model.listing_status,
        model.wfs_available_quantity,
        model.calculated_at,
    ).where(model.source_account_ref == source_account_ref)
    if after is not None:
        statement = statement.where(tuple_(model.store_id, model.item_id) > after)
    rows = session.execute(statement.order_by(model.store_id, model.item_id).limit(limit + 1)).all()
    page = tuple(_snapshot(row) for row in rows[:limit])
    next_cursor = (page[-1].store_id, page[-1].item_id) if len(rows) > limit else None
    return ListingSnapshotPage(page, next_cursor)


def get_listing_snapshots_by_keys(
    session: Session,
    *,
    principal: Principal,
    source_account_ref: str,
    keys: tuple[tuple[str, str], ...],
) -> tuple[ListingSnapshot, ...]:
    """Fetch exact Listing keys without a cross-account fallback or fuzzy match."""
    if (
        not _valid_key(source_account_ref)
        or not isinstance(keys, tuple)
        or not 1 <= len(keys) <= MAX_PAGE
        or any(
            not isinstance(key, tuple)
            or len(key) != 2
            or any(not _valid_key(value) for value in key)
            for key in keys
        )
    ):
        raise ContractError("INVALID_LISTING_KEYS")
    if len(set(keys)) != len(keys):
        raise ContractError("INVALID_LISTING_KEYS")
    _authorized_account(session, principal, source_account_ref)
    model = ListingManagementCurrentMart
    rows = session.execute(
        select(
            model.store_id,
            model.item_id,
            model.listing_status,
            model.wfs_available_quantity,
            model.calculated_at,
        ).where(
            model.source_account_ref == source_account_ref,
            tuple_(model.store_id, model.item_id).in_(keys),
        )
    ).all()
    found = {(row.store_id, row.item_id): _snapshot(row) for row in rows}
    return tuple(found[key] for key in keys if key in found)
