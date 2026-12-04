"""B01 Listing snapshot adapter for the approved provider read boundary only."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError, config_hash
from app.modules.automation.provider_sdk import SourcePage, SourceRecord
from app.modules.data_pages.models import ListingManagementCurrentMart

_FIELDS = frozenset(
    {
        "source_account_ref",
        "store_id",
        "item_id",
        "listing_status",
        "wfs_available_quantity",
        "calculated_at",
        "snapshot_revision",
    }
)


def _record(row: object, fields: frozenset[str]) -> SourceRecord:
    # This is a snapshot fingerprint, not an event sequence or a sync cursor.
    revision = config_hash(
        [
            row.source_account_ref,
            row.store_id,
            row.item_id,
            row.listing_status,
            str(row.wfs_available_quantity) if row.wfs_available_quantity is not None else None,
            row.calculated_at.isoformat(),
        ]
    )
    values = {
        "source_account_ref": row.source_account_ref,
        "store_id": row.store_id,
        "item_id": row.item_id,
        "listing_status": row.listing_status,
        "wfs_available_quantity": row.wfs_available_quantity,
        "calculated_at": row.calculated_at,
        "snapshot_revision": revision,
    }
    return SourceRecord(
        object_key=(row.store_id, row.item_id),
        scope_key=row.source_account_ref,
        source_version=1,
        source_revision=revision,
        as_of=row.calculated_at,
        values={field: values[field] for field in fields},
    )


class ListingReadAdapter:
    """Read only the B01 columns; ProviderReader must enforce IAM and read-only SQL.

    This adapter is not registered in a live catalog. The MART has no event
    revision, so its fingerprint must never be used as a change cursor.
    """

    def scan(
        self,
        session: Session,
        *,
        source_account_ref: str,
        fields: frozenset[str],
        as_of: datetime,
        cursor: str | None,
        limit: int,
    ) -> SourcePage:
        if (
            not isinstance(source_account_ref, str)
            or not 1 <= len(source_account_ref) <= 128
            or not fields <= _FIELDS
            or not isinstance(as_of, datetime)
            or as_of.tzinfo is None
            or type(limit) is not int
            or not 1 <= limit <= 500
        ):
            raise ContractError("INVALID_LISTING_ADAPTER_REQUEST")
        model = ListingManagementCurrentMart
        statement = select(
            model.id,
            model.source_account_ref,
            model.store_id,
            model.item_id,
            model.listing_status,
            model.wfs_available_quantity,
            model.calculated_at,
        ).where(model.source_account_ref == source_account_ref, model.calculated_at <= as_of)
        if cursor is not None:
            try:
                cursor_id = UUID(cursor)
            except (TypeError, ValueError):
                raise ContractError("SOURCE_CURSOR_INVALID") from None
            previous = session.execute(
                select(model.store_id, model.item_id).where(
                    model.id == cursor_id,
                    model.source_account_ref == source_account_ref,
                    model.calculated_at <= as_of,
                )
            ).one_or_none()
            if previous is None:
                raise ContractError("SOURCE_CURSOR_INVALID")
            statement = statement.where(
                tuple_(model.store_id, model.item_id) > (previous.store_id, previous.item_id)
            )
        rows = session.execute(
            statement.order_by(model.store_id, model.item_id).limit(limit + 1)
        ).all()
        page = rows[:limit]
        return SourcePage(
            tuple(_record(row, fields) for row in page),
            str(page[-1].id) if len(rows) > limit else None,
        )

    def get_by_keys(
        self,
        session: Session,
        *,
        source_account_ref: str,
        keys: tuple[tuple[str, ...], ...],
        fields: frozenset[str],
        as_of: datetime,
    ) -> tuple[SourceRecord, ...]:
        if (
            not isinstance(source_account_ref, str)
            or not 1 <= len(source_account_ref) <= 128
            or not fields <= _FIELDS
            or not isinstance(as_of, datetime)
            or as_of.tzinfo is None
            or not isinstance(keys, tuple)
            or not 1 <= len(keys) <= 500
            or any(not isinstance(key, tuple) or len(key) != 2 for key in keys)
        ):
            raise ContractError("INVALID_LISTING_ADAPTER_REQUEST")
        model = ListingManagementCurrentMart
        rows = session.execute(
            select(
                model.source_account_ref,
                model.store_id,
                model.item_id,
                model.listing_status,
                model.wfs_available_quantity,
                model.calculated_at,
            ).where(
                model.source_account_ref == source_account_ref,
                model.calculated_at <= as_of,
                tuple_(model.store_id, model.item_id).in_(keys),
            )
        ).all()
        found = {(row.store_id, row.item_id): _record(row, fields) for row in rows}
        return tuple(found[key] for key in keys if key in found)
