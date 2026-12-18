from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from typing import cast as type_cast
from uuid import UUID

from sqlalchemy import (
    Date,
    Select,
    String,
    and_,
    case,
    cast,
    delete,
    exists,
    func,
    or_,
    select,
    table,
    text,
    tuple_,
)
from sqlalchemy import (
    column as sql_column,
)
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.modules.data_pages.listing_exact_facets import (
    complete_facet_batch_items,
    complete_facet_batch_statement,
    facet_option,
    facet_option_statement,
    facet_predicate,
    listing_facet,
    parse_exact_filters,
)
from app.modules.data_pages.listing_sort import listing_order_columns
from app.modules.data_pages.models import (
    DailySalesItemDayMart,
    ListingArchiveState,
    ListingGptAnalysisLink,
    ListingManagementCurrentMart,
    ListingWfsFirstStock,
    OrderProfitSkuDayMart,
    ProductCustomTag,
    ProductCustomTagAssignment,
    WalmartListingDimension,
    WalmartListingInventoryDailyFact,
)
from app.modules.data_pages.sales_report_sort import sql_order
from app.modules.walmart_monitor.models import (
    RawWalmartMonitorEvent,
    WalmartMonitorListingCurrent,
)

DAILY_SALES_SEARCH_COLUMNS: dict[str, ColumnElement[str | None]] = {
    "sku": DailySalesItemDayMart.local_sku,
    "msku": DailySalesItemDayMart.msku,
    "item_id": DailySalesItemDayMart.item_id,
    "product_name": DailySalesItemDayMart.local_name,
}

ORDER_PROFIT_SEARCH_COLUMNS: dict[str, ColumnElement[str | None]] = {
    "sku": OrderProfitSkuDayMart.local_sku,
    "item_id": cast(OrderProfitSkuDayMart.item_ids_json, String),
    "product_name": OrderProfitSkuDayMart.local_sku,
}

LISTING_SEARCH_COLUMNS: dict[str, ColumnElement[str | None]] = {
    "sku": ListingManagementCurrentMart.local_sku,
    "msku": ListingManagementCurrentMart.msku,
    "item_id": ListingManagementCurrentMart.item_id,
    "title": ListingManagementCurrentMart.title,
}


PRODUCT_INFO_CURRENT = table(
    "dwd_lingxing_sku_product_info_current",
    sql_column("source_account_ref", String()),
    sql_column("lingxing_sku_code", String()),
    sql_column("owner_uid", String()),
    sql_column("owner_name", String()),
    sql_column("product_developer_uid", String()),
    sql_column("product_developer_name", String()),
)


LISTING_WFS_LA_LOCKED = table(
    "listing_wfs_first_stock_la_locked",
    sql_column("source_account_ref", String()),
    sql_column("store_id", String()),
    sql_column("item_id", String()),
    sql_column("first_wfs_available_date_la", Date()),
)


@dataclass(frozen=True)
class ListingManagementRowProjection:
    """Listing row plus SKU owner/developer fields resolved from ProductInfo current."""

    listing: ListingManagementCurrentMart
    listing_start_source_raw: str | None
    owner_uid: str | None
    owner_name: str | None
    product_developer_uid: str | None
    product_developer_name: str | None
    launch_date_cn: date | None = None
    first_wfs_seen_at_utc: datetime | None = None
    first_wfs_available_date_la: date | None = None
    effective_title: str | None = None
    effective_strike_price_amount: Decimal | None = None
    effective_strike_price_currency_code: str | None = None
    effective_sale_price_amount: Decimal | None = None
    effective_sale_price_currency_code: str | None = None
    effective_category: str | None = None
    effective_buybox_status: str | None = None
    effective_walmart_seller: str | None = None
    effective_is_hijacked: bool | None = None
    effective_average_rating: Decimal | None = None
    effective_review_count: int | None = None
    effective_brand: str | None = None
    effective_lifecycle_status: str | None = None
    monitor_raw_parsed: dict[str, Any] | None = None
    monitor_checked_at: datetime | None = None
    monitor_source: str | None = None

    def __getattr__(self, name: str) -> object:
        effective = f"effective_{name}"
        if effective in self.__dataclass_fields__:
            return object.__getattribute__(self, effective)
        return getattr(self.listing, name)

    @property
    def id(self) -> UUID:
        return type_cast(UUID, self.listing.id)

    @property
    def source_account_ref(self) -> str:
        return type_cast(str, self.listing.source_account_ref)

    @property
    def item_id(self) -> str:
        return type_cast(str, self.listing.item_id)


def _listing_projection(row: Sequence[object]) -> ListingManagementRowProjection:
    listing = row[0]
    if not isinstance(listing, ListingManagementCurrentMart):
        raise TypeError("Listing projection row is missing its MART entity")
    return ListingManagementRowProjection(
        listing=listing,
        listing_start_source_raw=row[1],  # type: ignore[arg-type]
        launch_date_cn=row[2],  # type: ignore[arg-type]
        first_wfs_seen_at_utc=row[3],  # type: ignore[arg-type]
        owner_uid=row[4],  # type: ignore[arg-type]
        owner_name=row[5],  # type: ignore[arg-type]
        product_developer_uid=row[6],  # type: ignore[arg-type]
        product_developer_name=row[7],  # type: ignore[arg-type]
        effective_title=row[8],  # type: ignore[arg-type]
        effective_strike_price_amount=row[9],  # type: ignore[arg-type]
        effective_strike_price_currency_code=row[10],  # type: ignore[arg-type]
        effective_sale_price_amount=row[11],  # type: ignore[arg-type]
        effective_sale_price_currency_code=row[12],  # type: ignore[arg-type]
        effective_category=row[13],  # type: ignore[arg-type]
        effective_buybox_status=row[14],  # type: ignore[arg-type]
        effective_walmart_seller=row[15],  # type: ignore[arg-type]
        effective_is_hijacked=row[16],  # type: ignore[arg-type]
        effective_average_rating=row[17],  # type: ignore[arg-type]
        effective_review_count=row[18],  # type: ignore[arg-type]
        effective_brand=row[19],  # type: ignore[arg-type]
        first_wfs_available_date_la=row[20],  # type: ignore[arg-type]
        effective_lifecycle_status=row[-1],  # last selected computed column
        monitor_raw_parsed=row[21],  # type: ignore[arg-type]
        monitor_checked_at=row[22],  # type: ignore[arg-type]
        monitor_source=row[23],  # type: ignore[arg-type]
    )


def _csv_values(value: str | None) -> list[str]:
    if value is None:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _listing_rating_warning_condition(rating):
    """Only a known positive rating strictly below 4.0 is a low rating."""
    return and_(rating.is_not(None), rating > 0, rating < 4)


def _listing_no_strike_condition(raw):
    """Match the table's monitor_has_strikethrough=False, not unknown data."""
    return and_(
        func.jsonb_typeof(func.jsonb_extract_path(raw, "hasStrikethrough")) == "boolean",
        func.jsonb_extract_path_text(raw, "hasStrikethrough") == "false",
    )


def _listing_buybox_exception_condition(buybox_status):
    """Known cart anomalies; out-of-stock alone is not a Buy Box anomaly."""
    return func.upper(func.trim(func.coalesce(buybox_status, ""))).in_(
        [
            "LOST",
            "NOT_OWNED",
            "SECONDARY",
            "OTHER",
            "未拥有",
            "NOT_FOUND",
            "CART_NOT_FOUND",
            "UNAVAILABLE",
        ]
    )


def _listing_exception_condition(no_strike, cart_exception, hijacked, wfs_available):
    """Confirmed commercial anomalies for in-stock Listings only."""
    return and_(
        func.coalesce(wfs_available, 0) > 0,
        or_(
            func.coalesce(no_strike, False),
            func.coalesce(cart_exception, False),
            hijacked.is_(True),
        ),
    )


def _listing_lifecycle_display(value):
    return func.coalesce(value, "待判定")


def _listing_grade_display(value):
    return case((value == "", "待评级"), else_=func.coalesce(value, "未分级"))


def _platform_filter_values(value: str | None) -> list[str]:
    values: list[str] = []
    for item in _csv_values(value):
        normalized = item.strip().lower()
        if normalized == "walmart":
            values.extend(["10008", "Walmart", "walmart"])
        elif normalized == "amazon":
            values.extend(["amazon", "Amazon"])
        elif normalized == "temu":
            values.extend(["temu", "TEMU"])
        else:
            values.append(item)
    return list(dict.fromkeys(values))


class DailySalesRepository:
    """Read-only persistence boundary for DATA-PAGES daily sales MART queries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _inventory_snapshot_table_ready(self) -> bool:
        """Return whether the inventory snapshot migration is already applied.

        The application code may be deployed before the database migration.
        In that state Daily Sales must remain readable and inventory is reported
        as unavailable instead of raising a 500 or falling back to fake history.
        """
        return bool(
            self.session.scalar(
                text("select to_regclass('public.fact_walmart_listing_inventory_daily')")
            )
        )

    def list_daily_sales(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        platform: str | None,
        store_id: str | None,
        owner_ref: str | None,
        search_field: str,
        keyword: str,
        batch_values: str,
        page: int,
        page_size: int,
        summary_only: bool = False,
        sort_field: str | None = None,
        sort_direction: str = "asc",
        sort_currency: str = "USD",
    ) -> tuple[Sequence[DailySalesItemDayMart], int, datetime | None]:
        statement = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            platform=platform,
            store_id=store_id,
            owner_ref=owner_ref,
            search_field=search_field,
            keyword=keyword,
            batch_values=batch_values,
        )
        total, latest_calculated_at = self.session.execute(
            statement.with_only_columns(
                func.count(),
                func.max(DailySalesItemDayMart.calculated_at),
                maintain_column_froms=True,
            ).order_by(None)
        ).one()
        if summary_only:
            return [], int(total or 0), latest_calculated_at
        is_single_day = start_date is not None and end_date is not None and start_date == end_date
        order_columns = (
            (
                func.coalesce(DailySalesItemDayMart.sales_qty, 0).desc(),
                func.coalesce(DailySalesItemDayMart.sales_amount, 0).desc(),
                DailySalesItemDayMart.business_date_la.desc(),
                DailySalesItemDayMart.store_name.asc(),
                DailySalesItemDayMart.local_sku.asc(),
                DailySalesItemDayMart.item_id.asc(),
            )
            if is_single_day
            else (
                DailySalesItemDayMart.business_date_la.desc(),
                func.coalesce(DailySalesItemDayMart.sales_qty, 0).desc(),
                func.coalesce(DailySalesItemDayMart.sales_amount, 0).desc(),
                DailySalesItemDayMart.store_name.asc(),
                DailySalesItemDayMart.local_sku.asc(),
                DailySalesItemDayMart.item_id.asc(),
            )
        )

        if sort_field:
            inventory = (
                WalmartListingInventoryDailyFact
                if sort_field == "wfs_inventory" and self._inventory_snapshot_table_ready()
                else None
            )
            order_columns = (
                sql_order(
                    DailySalesItemDayMart,
                    sort_field,
                    sort_direction,
                    sort_currency,
                    daily=True,
                    inventory=inventory,
                ),
                *order_columns,
            )
        # Stable unique tie-breaker, including when all selected values are NULL.
        order_columns = (*order_columns, DailySalesItemDayMart.id.asc())
        rows = self.session.scalars(
            statement.order_by(*order_columns).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return rows, int(total or 0), latest_calculated_at

    def daily_sales_inventory_snapshot_map(
        self,
        rows: Sequence[DailySalesItemDayMart],
    ) -> dict[tuple[date, str, str, str], object | None]:
        """Read inventory from the actual listing capture day.

        Daily-sales MART rows may be recalculated later. Therefore their persisted
        WFS inventory must never be trusted as a substitute for the historical
        point-in-time inventory snapshot.
        """
        if not self._inventory_snapshot_table_ready():
            return {}

        keys = {
            (
                row.business_date_la,
                row.source_account_ref,
                row.store_id,
                row.item_id,
            )
            for row in rows
            if row.business_date_la and row.source_account_ref and row.store_id and row.item_id
        }

        if not keys:
            return {}

        key_batch_size = 200
        key_list = sorted(keys)
        snapshot_rows = []

        for offset in range(0, len(key_list), key_batch_size):
            batch_keys = key_list[offset : offset + key_batch_size]
            snapshot_rows.extend(
                self.session.execute(
                    select(
                        WalmartListingInventoryDailyFact.snapshot_date_la,
                        WalmartListingInventoryDailyFact.source_account_ref,
                        WalmartListingInventoryDailyFact.store_id,
                        WalmartListingInventoryDailyFact.item_id,
                        WalmartListingInventoryDailyFact.wfs_available_quantity,
                    ).where(
                        tuple_(
                            WalmartListingInventoryDailyFact.snapshot_date_la,
                            WalmartListingInventoryDailyFact.source_account_ref,
                            WalmartListingInventoryDailyFact.store_id,
                            WalmartListingInventoryDailyFact.item_id,
                        ).in_(batch_keys)
                    )
                ).all()
            )

        return {
            (
                snapshot_date,
                source_account_ref,
                store_id,
                item_id,
            ): wfs_available_quantity
            for (
                snapshot_date,
                source_account_ref,
                store_id,
                item_id,
                wfs_available_quantity,
            ) in snapshot_rows
        }

    def daily_sales_summary(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        platform: str | None,
        store_id: str | None,
        owner_ref: str | None,
        search_field: str,
        keyword: str,
        batch_values: str,
    ) -> tuple[
        object,
        object,
        object,
        str | None,
        object,
        str | None,
        object,
        object,
        str | None,
        object | None,
    ]:
        """Aggregate daily-sales metrics for the full filtered range, independent of pagination."""
        statement = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            platform=platform,
            store_id=store_id,
            owner_ref=owner_ref,
            search_field=search_field,
            keyword=keyword,
            batch_values=batch_values,
        )

        # Inventory is a point-in-time metric.
        # Find the latest business date in the full filtered Daily Sales result,
        # then aggregate only genuine snapshots captured for that same LA date.
        summary_base = (
            statement.with_only_columns(
                DailySalesItemDayMart.business_date_la,
                DailySalesItemDayMart.source_account_ref,
                DailySalesItemDayMart.store_id,
                DailySalesItemDayMart.item_id,
            )
            .order_by(None)
            .distinct()
            .subquery()
        )

        latest_inventory_date = self.session.scalar(
            select(func.max(summary_base.c.business_date_la))
        )

        latest_wfs_available_quantity = None

        if latest_inventory_date is not None and self._inventory_snapshot_table_ready():
            expected_inventory_rows = self.session.scalar(
                select(func.count())
                .select_from(summary_base)
                .where(summary_base.c.business_date_la == latest_inventory_date)
            )

            inventory_row = self.session.execute(
                select(
                    func.count(WalmartListingInventoryDailyFact.wfs_available_quantity),
                    func.sum(WalmartListingInventoryDailyFact.wfs_available_quantity),
                )
                .select_from(WalmartListingInventoryDailyFact)
                .join(
                    summary_base,
                    and_(
                        summary_base.c.business_date_la
                        == WalmartListingInventoryDailyFact.snapshot_date_la,
                        summary_base.c.source_account_ref
                        == WalmartListingInventoryDailyFact.source_account_ref,
                        summary_base.c.store_id == WalmartListingInventoryDailyFact.store_id,
                        summary_base.c.item_id == WalmartListingInventoryDailyFact.item_id,
                    ),
                )
                .where(WalmartListingInventoryDailyFact.snapshot_date_la == latest_inventory_date)
            ).one()

            expected_count = int(expected_inventory_rows or 0)
            captured_count = int(inventory_row[0] or 0)

            # Do not present a partial inventory total as complete.
            if expected_count > 0 and captured_count == expected_count:
                latest_wfs_available_quantity = inventory_row[1]

        row = self.session.execute(
            statement.with_only_columns(
                func.coalesce(func.sum(DailySalesItemDayMart.sales_qty), 0),
                func.coalesce(func.sum(DailySalesItemDayMart.order_count), 0),
                func.coalesce(func.sum(DailySalesItemDayMart.sales_amount), 0),
                func.max(DailySalesItemDayMart.sales_currency_code),
                func.coalesce(func.sum(DailySalesItemDayMart.gross_profit_amount), 0),
                func.max(DailySalesItemDayMart.gross_profit_currency_code),
                func.coalesce(func.sum(DailySalesItemDayMart.ad_spend_amount), 0),
                func.coalesce(func.sum(DailySalesItemDayMart.sem_ad_spend_amount), 0),
                func.max(DailySalesItemDayMart.ad_spend_currency_code),
            ).order_by(None)
        ).one()

        return (
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            row[6],
            row[7],
            row[8],
            latest_wfs_available_quantity,
        )

    def refund_event_summary(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        platform: str | None,
        store_id: str | None,
        owner_ref: str | None,
        search_field: str,
        keyword: str,
        batch_values: str,
    ) -> tuple[object, object, object, str | None]:
        """Aggregate refund quantity and refund loss from recalculated Daily Sales MART."""

        statement = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            platform=platform,
            store_id=store_id,
            owner_ref=owner_ref,
            search_field=search_field,
            keyword=keyword,
            batch_values=batch_values,
        )

        row = self.session.execute(
            statement.with_only_columns(
                func.coalesce(func.sum(DailySalesItemDayMart.return_qty), 0),
                func.coalesce(func.sum(DailySalesItemDayMart.refund_amount), 0),
                func.coalesce(
                    func.sum(
                        func.coalesce(DailySalesItemDayMart.refund_amount, 0)
                        * (1 - func.coalesce(DailySalesItemDayMart.commission_rate, 0))
                    ),
                    0,
                ),
                func.max(DailySalesItemDayMart.refund_currency_code),
            ).order_by(None)
        ).one()

        return row[0], row[1], row[2], row[3]

    def order_profit_trend(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        platform: str | None,
        store_id: str | None,
        owner_ref: str | None,
        search_field: str,
        keyword: str,
    ) -> Sequence[object]:
        """Aggregate lightweight order-profit chart points by date.

        Chart rendering only needs one row per day, not product/SKU detail rows.
        """
        base = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            platform=platform,
            store_id=store_id,
            owner_ref=owner_ref,
            search_field=search_field,
            keyword=keyword,
            batch_values="",
        ).subquery()

        return self.session.execute(
            select(
                base.c.business_date_la.label("date"),
                func.coalesce(func.sum(base.c.sales_qty), 0).label("sales_qty"),
                func.coalesce(func.sum(base.c.order_count), 0).label("order_count"),
                func.coalesce(func.sum(base.c.sales_amount), 0).label("sales_amount"),
                func.max(base.c.sales_currency_code).label("sales_currency_code"),
                func.coalesce(func.sum(base.c.return_qty), 0).label("return_qty"),
                func.coalesce(func.sum(base.c.refund_amount), 0).label("refund_amount"),
                func.coalesce(
                    func.sum(
                        func.coalesce(base.c.refund_amount, 0)
                        * (1 - func.coalesce(base.c.commission_rate, 0))
                    ),
                    0,
                ).label("refund_loss_amount"),
                func.max(base.c.refund_currency_code).label("refund_currency_code"),
                func.coalesce(func.sum(base.c.gross_profit_amount), 0).label("order_profit_amount"),
                func.max(base.c.gross_profit_currency_code).label("order_profit_currency_code"),
                func.coalesce(func.sum(base.c.ad_spend_amount), 0).label("ad_spend_amount"),
                func.coalesce(func.sum(base.c.sem_ad_spend_amount), 0).label("sem_ad_spend_amount"),
                func.coalesce(
                    func.sum(
                        func.coalesce(base.c.ad_spend_amount, 0)
                        + func.coalesce(base.c.sem_ad_spend_amount, 0)
                    ),
                    0,
                ).label("total_ad_spend_amount"),
                func.max(base.c.ad_spend_currency_code).label("ad_spend_currency_code"),
            )
            .group_by(base.c.business_date_la)
            .order_by(base.c.business_date_la.asc())
        ).all()

    def filter_options(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        platform: str | None,
        store_id: str | None,
        owner_ref: str | None,
        search_field: str,
        keyword: str,
    ) -> dict[str, list[tuple[str, str, int]]]:
        """Return filter options from the full filtered daily-sales range, not the current page."""

        # Faceted filter logic:
        # - platform options are filtered by selected owner/store,
        #   but not by selected platform itself.
        # - owner options are filtered by selected platform/store,
        #   but not by selected owner itself.
        # - store options are filtered by selected platform/owner,
        #   but not by selected store itself.
        platform_base = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            platform=None,
            store_id=store_id,
            owner_ref=owner_ref,
            search_field=search_field,
            keyword=keyword,
        ).subquery()

        owner_base = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            platform=platform,
            store_id=store_id,
            owner_ref=None,
            search_field=search_field,
            keyword=keyword,
        ).subquery()

        store_base = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            platform=platform,
            store_id=None,
            owner_ref=owner_ref,
            search_field=search_field,
            keyword=keyword,
        ).subquery()

        platform_rows = self.session.execute(
            select(
                platform_base.c.platform_code,
                func.count().label("count"),
            )
            .where(platform_base.c.platform_code.is_not(None))
            .group_by(platform_base.c.platform_code)
            .order_by(platform_base.c.platform_code)
        ).all()

        owner_rows = self.session.execute(
            select(
                owner_base.c.owner_ref,
                func.count().label("count"),
            )
            .where(
                owner_base.c.owner_ref.is_not(None),
                func.trim(cast(owner_base.c.owner_ref, String)) != "",
            )
            .group_by(owner_base.c.owner_ref)
            .order_by(owner_base.c.owner_ref)
        ).all()

        store_value = func.coalesce(store_base.c.store_name, store_base.c.store_id)
        store_rows = self.session.execute(
            select(
                store_value.label("store_value"),
                func.count().label("count"),
            )
            .where(
                store_value.is_not(None),
                func.trim(cast(store_value, String)) != "",
            )
            .group_by(store_value)
            .order_by(store_value)
        ).all()

        return {
            "platforms": [
                (str(value), str(value), int(count or 0))
                for value, count in platform_rows
                if value is not None and str(value).strip()
            ],
            "owners": [
                (str(value), str(value), int(count or 0))
                for value, count in owner_rows
                if value is not None and str(value).strip()
            ],
            "stores": [
                (str(value), str(value), int(count or 0))
                for value, count in store_rows
                if value is not None and str(value).strip()
            ],
        }

    def _filtered_statement(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        platform: str | None,
        store_id: str | None,
        owner_ref: str | None,
        search_field: str,
        keyword: str,
        batch_values: str = "",
    ) -> Select[tuple[DailySalesItemDayMart]]:
        statement = select(DailySalesItemDayMart).where(
            DailySalesItemDayMart.source_account_ref.in_(account_refs)
        )
        if start_date is not None:
            statement = statement.where(DailySalesItemDayMart.business_date_la >= start_date)
        if end_date is not None:
            statement = statement.where(DailySalesItemDayMart.business_date_la <= end_date)
        platform_values = _platform_filter_values(platform)
        if platform_values:
            statement = statement.where(DailySalesItemDayMart.platform_code.in_(platform_values))
        store_values = _csv_values(store_id)
        if store_values:
            statement = statement.where(
                or_(
                    DailySalesItemDayMart.store_id.in_(store_values),
                    DailySalesItemDayMart.store_name.in_(store_values),
                )
            )
        owner_values = _csv_values(owner_ref)
        if owner_values:
            statement = statement.where(DailySalesItemDayMart.owner_ref.in_(owner_values))
        search_column = DAILY_SALES_SEARCH_COLUMNS.get(
            search_field,
            DailySalesItemDayMart.local_sku,
        )
        normalized_keyword = keyword.strip()
        if normalized_keyword:
            like_value = f"%{normalized_keyword}%"
            if search_field == "product_name":
                statement = statement.where(
                    or_(
                        DailySalesItemDayMart.local_name.ilike(like_value),
                        DailySalesItemDayMart.title.ilike(like_value),
                    )
                )
            else:
                statement = statement.where(search_column.ilike(like_value))

        batch_filter_values = _csv_values(batch_values)
        if batch_filter_values:
            if search_field == "product_name":
                statement = statement.where(
                    or_(
                        DailySalesItemDayMart.local_name.in_(batch_filter_values),
                        DailySalesItemDayMart.title.in_(batch_filter_values),
                    )
                )
            else:
                statement = statement.where(search_column.in_(batch_filter_values))
        return statement


class OrderProfitRepository:
    """Read-only persistence boundary for DATA-PAGES order-profit MART queries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def list_order_profit(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        store_id: str | None,
        search_field: str,
        keyword: str,
        page: int,
        page_size: int,
        sort_field: str | None = None,
        sort_direction: str = "asc",
        sort_currency: str = "USD",
    ) -> tuple[Sequence[OrderProfitSkuDayMart], int, datetime | None]:
        statement = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            store_id=store_id,
            search_field=search_field,
            keyword=keyword,
        )
        total = self.session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        latest_calculated_at = self.session.scalar(
            statement.with_only_columns(func.max(OrderProfitSkuDayMart.calculated_at)).order_by(
                None
            )
        )
        order_columns = (
            func.coalesce(OrderProfitSkuDayMart.sales_qty, 0).desc(),
            func.coalesce(OrderProfitSkuDayMart.sales_amount, 0).desc(),
            OrderProfitSkuDayMart.business_date_la.desc(),
            OrderProfitSkuDayMart.local_sku.asc(),
            OrderProfitSkuDayMart.id.asc(),
        )
        if sort_field:
            order_columns = (
                sql_order(
                    OrderProfitSkuDayMart, sort_field, sort_direction, sort_currency, daily=False
                ),
                *order_columns,
            )
        rows = self.session.scalars(
            statement.order_by(*order_columns).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return rows, int(total or 0), latest_calculated_at

    def order_profit_summary(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        store_id: str | None,
        search_field: str,
        keyword: str,
    ) -> tuple[
        object,
        object,
        object,
        str | None,
        object,
        object,
        object,
        str | None,
        object,
        str | None,
        object,
        object,
        str | None,
    ]:
        """Aggregate order-profit metrics for the full filtered range, independent of pagination."""
        statement = self._filtered_statement(
            account_refs=account_refs,
            start_date=start_date,
            end_date=end_date,
            store_id=store_id,
            search_field=search_field,
            keyword=keyword,
        )

        row = self.session.execute(
            statement.with_only_columns(
                func.coalesce(func.sum(OrderProfitSkuDayMart.sales_qty), 0),
                func.coalesce(func.sum(OrderProfitSkuDayMart.order_count), 0),
                func.coalesce(func.sum(OrderProfitSkuDayMart.sales_amount), 0),
                func.max(OrderProfitSkuDayMart.sales_currency_code),
                func.coalesce(func.sum(OrderProfitSkuDayMart.return_qty), 0),
                func.coalesce(func.sum(OrderProfitSkuDayMart.refund_amount), 0),
                func.coalesce(func.sum(OrderProfitSkuDayMart.refund_loss_amount), 0),
                func.max(OrderProfitSkuDayMart.sales_currency_code),
                func.coalesce(func.sum(OrderProfitSkuDayMart.gross_profit_amount), 0),
                func.max(OrderProfitSkuDayMart.gross_profit_currency_code),
                func.coalesce(func.sum(OrderProfitSkuDayMart.ad_spend_amount), 0),
                func.coalesce(func.sum(OrderProfitSkuDayMart.sem_ad_spend_amount), 0),
                func.max(OrderProfitSkuDayMart.sales_currency_code),
            ).order_by(None)
        ).one()

        return (
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            row[6],
            row[7],
            row[8],
            row[9],
            row[10],
            row[11],
            row[12],
        )

    def _filtered_statement(
        self,
        *,
        account_refs: frozenset[str],
        start_date: date | None,
        end_date: date | None,
        store_id: str | None,
        search_field: str,
        keyword: str,
    ) -> Select[tuple[OrderProfitSkuDayMart]]:
        statement = select(OrderProfitSkuDayMart).where(
            OrderProfitSkuDayMart.source_account_ref.in_(account_refs)
        )
        if start_date is not None:
            statement = statement.where(OrderProfitSkuDayMart.business_date_la >= start_date)
        if end_date is not None:
            statement = statement.where(OrderProfitSkuDayMart.business_date_la <= end_date)
        if store_id is not None:
            statement = statement.where(OrderProfitSkuDayMart.store_ids_json.contains([store_id]))
        normalized_keyword = keyword.strip()
        if normalized_keyword:
            column = ORDER_PROFIT_SEARCH_COLUMNS.get(search_field, OrderProfitSkuDayMart.local_sku)
            statement = statement.where(column.ilike(f"%{normalized_keyword}%"))
        return statement


class ListingManagementRepository:
    """Read-only persistence boundary for DATA-PAGES listing-management MART queries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def list_listings(
        self,
        *,
        account_refs: frozenset[str],
        store_id: str | None,
        owner_ref: str | None = "",
        product_type: str | None = "",
        status: str | None = "",
        tag: str | None = "",
        archive_status: str | None = "",
        product_tag: str = "",
        custom_tag: str = "",
        lifecycle: str = "",
        grade: str = "",
        exact_filters: str = "",
        summary_filter: str = "total",
        sort_by: str = "",
        search_field: str,
        keyword: str,
        batch_values: str = "",
        page: int,
        page_size: int,
    ) -> tuple[Sequence[ListingManagementRowProjection], int, datetime | None]:
        statement = self._filtered_listing_statement(
            account_refs=account_refs,
            store_id=store_id,
            owner_ref=owner_ref,
            product_type=product_type,
            status=status,
            tag=tag,
            archive_status=archive_status,
            product_tag=product_tag,
            custom_tag=custom_tag,
            lifecycle=lifecycle,
            grade=grade,
            exact_filters=exact_filters,
            summary_filter=summary_filter,
            search_field=search_field,
            keyword=keyword,
            batch_values=batch_values,
        )

        # Count and latest timestamp share the same filtered row set; evaluate
        # them in one aggregate query instead of two independent scans.
        base = statement.order_by(None).subquery()
        total, latest_calculated_at = self.session.execute(
            select(func.count(), func.max(base.c.calculated_at)).select_from(base)
        ).one()

        rows = self.session.execute(
            statement.order_by(
                *listing_order_columns(
                    statement.selected_columns,
                    sort_by,
                    _listing_exception_condition,
                    _listing_buybox_exception_condition,
                    _listing_no_strike_condition,
                )
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()

        projected = [_listing_projection(row) for row in rows]
        return projected, int(total or 0), latest_calculated_at

    def export_listings(
        self,
        *,
        account_refs: frozenset[str],
        store_id: str | None,
        owner_ref: str | None = "",
        product_type: str | None = "",
        status: str | None = "",
        tag: str | None = "",
        archive_status: str | None = "",
        product_tag: str = "",
        custom_tag: str = "",
        lifecycle: str = "",
        grade: str = "",
        exact_filters: str = "",
        summary_filter: str = "total",
        sort_by: str = "",
        search_field: str,
        keyword: str,
        batch_values: str = "",
        max_rows: int = 10000,
    ) -> Sequence[ListingManagementRowProjection]:
        statement = self._filtered_listing_statement(
            account_refs=account_refs,
            store_id=store_id,
            owner_ref=owner_ref,
            product_type=product_type,
            status=status,
            tag=tag,
            archive_status=archive_status,
            product_tag=product_tag,
            custom_tag=custom_tag,
            lifecycle=lifecycle,
            grade=grade,
            exact_filters=exact_filters,
            summary_filter=summary_filter,
            search_field=search_field,
            keyword=keyword,
            batch_values=batch_values,
        )

        rows = self.session.execute(
            statement.order_by(
                *listing_order_columns(
                    statement.selected_columns,
                    sort_by,
                    _listing_exception_condition,
                    _listing_buybox_exception_condition,
                    _listing_no_strike_condition,
                )
            ).limit(max_rows)
        ).all()

        return [_listing_projection(row) for row in rows]

    def listing_summary(
        self,
        *,
        account_refs: frozenset[str],
        store_id: str | None,
        owner_ref: str | None,
        product_type: str | None,
        status: str | None,
        tag: str | None,
        archive_status: str | None = "",
        product_tag: str = "",
        custom_tag: str = "",
        lifecycle: str = "",
        grade: str = "",
        exact_filters: str = "",
        search_field: str,
        keyword: str,
        batch_values: str,
    ) -> tuple[int, int, int, int, int, int, int]:
        statement = self._filtered_listing_statement(
            account_refs=account_refs,
            store_id=store_id,
            owner_ref=owner_ref,
            product_type=product_type,
            status=status,
            tag=tag,
            archive_status=archive_status,
            product_tag=product_tag,
            custom_tag=custom_tag,
            lifecycle=lifecycle,
            grade=grade,
            exact_filters=exact_filters,
            summary_filter="total",
            search_field=search_field,
            keyword=keyword,
            batch_values=batch_values,
        )
        base = statement.order_by(None).subquery()

        online_condition = func.coalesce(base.c.wfs_available_quantity, 0) > 0
        buybox_exception_condition = _listing_buybox_exception_condition(
            base.c.effective_buybox_status
        )
        rating_warning_condition = _listing_rating_warning_condition(
            base.c.effective_average_rating
        )
        resold_warning_condition = base.c.effective_is_hijacked.is_(True)
        strike_price_exception_condition = _listing_no_strike_condition(base.c.monitor_raw_parsed)
        listing_exception_condition = _listing_exception_condition(
            strike_price_exception_condition,
            buybox_exception_condition,
            base.c.effective_is_hijacked,
            base.c.wfs_available_quantity,
        )

        row = self.session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(case((online_condition, 1), else_=0)), 0),
                func.coalesce(func.sum(case((buybox_exception_condition, 1), else_=0)), 0),
                func.coalesce(func.sum(case((rating_warning_condition, 1), else_=0)), 0),
                func.coalesce(func.sum(case((resold_warning_condition, 1), else_=0)), 0),
                func.coalesce(func.sum(case((strike_price_exception_condition, 1), else_=0)), 0),
                func.coalesce(func.sum(case((listing_exception_condition, 1), else_=0)), 0),
            ).select_from(base)
        ).one()

        return (
            int(row[0] or 0),
            int(row[1] or 0),
            int(row[2] or 0),
            int(row[3] or 0),
            int(row[4] or 0),
            int(row[5] or 0),
            int(row[6] or 0),
        )

    def listing_complete_facet_batch(
        self,
        *,
        fields: list[str],
        exact_filters: str = "",
        **filters: Any,
    ) -> dict[str, Any]:
        selected = parse_exact_filters(exact_filters)
        # Filters outside this request are common to every branch. Apply them
        # once before the shared CTE instead of repeating them 18 times.
        requested = set(fields)
        common = {field: values for field, values in selected.items() if field not in requested}
        varying = {field: values for field, values in selected.items() if field in requested}
        statement = self._filtered_listing_statement(
            **filters,
            exact_filters=json.dumps(common, ensure_ascii=False),
        )
        query = complete_facet_batch_statement(
            statement,
            fields,
            varying,
            _listing_exception_condition,
            _listing_buybox_exception_condition,
            _listing_no_strike_condition,
        )
        rows = self.session.execute(query).all()
        result = complete_facet_batch_items(fields, rows)
        return result

    def listing_exact_facet_options(
        self,
        *,
        field: str,
        offset: int,
        limit: int,
        exact_filters: str = "",
        **filters: Any,
    ) -> dict[str, Any]:
        # Self-excluding faceting: selected values in other dimensions remain active.
        selected = parse_exact_filters(exact_filters)
        selected.pop(field, None)
        statement = self._filtered_listing_statement(
            **filters, exact_filters=json.dumps(selected, ensure_ascii=False)
        )
        base = statement.order_by(None).subquery()
        facet = listing_facet(
            base.c,
            field,
            _listing_exception_condition,
            _listing_buybox_exception_condition,
            _listing_no_strike_condition,
        )
        rows = self.session.execute(
            facet_option_statement(base, facet, field).offset(offset).limit(limit + 1)
        ).all()
        return {
            "options": [facet_option(field, value, count) for value, count in rows[:limit]],
            "has_more": len(rows) > limit,
        }

    def listing_filter_options(
        self,
        *,
        account_refs: frozenset[str],
    ) -> dict[str, list[tuple[str, str, int]]]:
        statement = self._filtered_listing_statement(
            account_refs=account_refs,
            store_id="",
            owner_ref="",
            product_type="",
            status="",
            tag="",
            summary_filter="total",
            search_field="sku",
            keyword="",
            batch_values="",
        )
        base = statement.order_by(None).subquery()

        store_value = func.coalesce(base.c.store_name, base.c.store_id)
        owner_value = func.coalesce(base.c.owner_name, base.c.owner_ref, base.c.owner_uid)
        product_type_value = base.c.effective_category

        store_rows = self.session.execute(
            select(store_value.label("value"), func.count().label("count"))
            .where(store_value.is_not(None), func.trim(cast(store_value, String)) != "")
            .group_by(store_value)
            .order_by(store_value)
        ).all()

        owner_rows = self.session.execute(
            select(owner_value.label("value"), func.count().label("count"))
            .where(owner_value.is_not(None), func.trim(cast(owner_value, String)) != "")
            .group_by(owner_value)
            .order_by(owner_value)
        ).all()

        product_type_rows = self.session.execute(
            select(product_type_value.label("value"), func.count().label("count"))
            .where(
                product_type_value.is_not(None),
                func.trim(cast(product_type_value, String)) != "",
            )
            .group_by(product_type_value)
            .order_by(product_type_value)
        ).all()

        lifecycle_value = _listing_lifecycle_display(base.c.effective_lifecycle_status)
        grade_value = _listing_grade_display(base.c.product_grade)
        lifecycle_rows = self.session.execute(
            select(lifecycle_value, func.count())
            .group_by(lifecycle_value)
            .order_by(lifecycle_value)
        ).all()
        grade_rows = self.session.execute(
            select(grade_value, func.count()).group_by(grade_value).order_by(grade_value)
        ).all()
        product_tag_counter: dict[str, int] = {}
        for tags in self.session.scalars(select(base.c.product_tags_json)):
            if not isinstance(tags, list):
                continue
            names = {
                tag["label"]
                for tag in tags
                if isinstance(tag, dict)
                and isinstance(tag.get("label"), str)
                and tag["label"].strip()
            }
            for name in names:
                product_tag_counter[name] = product_tag_counter.get(name, 0) + 1

        tag_counter: dict[str, int] = {}
        tag_source_rows = self.session.scalars(
            select(base.c.tags_json).where(base.c.tags_json.is_not(None))
        ).all()
        for tags in tag_source_rows:
            if not isinstance(tags, list):
                continue
            for item in tags:
                if isinstance(item, str):
                    name = item.strip()
                elif isinstance(item, dict):
                    raw = item.get("name") or item.get("label") or item.get("title")
                    name = str(raw).strip() if raw is not None else ""
                else:
                    name = ""
                if name:
                    tag_counter[name] = tag_counter.get(name, 0) + 1

        return {
            "stores": [
                (str(value), str(value), int(count or 0))
                for value, count in store_rows
                if value is not None and str(value).strip()
            ],
            "owners": [
                (str(value), str(value), int(count or 0))
                for value, count in owner_rows
                if value is not None and str(value).strip()
            ],
            "product_types": [
                (str(value), str(value), int(count or 0))
                for value, count in product_type_rows
                if value is not None and str(value).strip()
            ],
            "product_tags": [
                (name, name, count) for name, count in sorted(product_tag_counter.items())
            ],
            "lifecycles": [
                (str(value), str(value), int(count or 0))
                for value, count in lifecycle_rows
                if value is not None and str(value).strip()
            ],
            "grades": [
                (str(value), str(value), int(count or 0))
                for value, count in grade_rows
                if value is not None and str(value).strip()
            ],
            "tags": [
                (name, name, count)
                for name, count in sorted(tag_counter.items(), key=lambda item: item[0])
            ],
        }

    def _owner_lookup(self):
        return (
            select(
                PRODUCT_INFO_CURRENT.c.source_account_ref.label("source_account_ref"),
                PRODUCT_INFO_CURRENT.c.lingxing_sku_code.label("lingxing_sku_code"),
                func.max(PRODUCT_INFO_CURRENT.c.owner_uid).label("owner_uid"),
                func.max(PRODUCT_INFO_CURRENT.c.owner_name).label("owner_name"),
                func.max(PRODUCT_INFO_CURRENT.c.product_developer_uid).label(
                    "product_developer_uid"
                ),
                func.max(PRODUCT_INFO_CURRENT.c.product_developer_name).label(
                    "product_developer_name"
                ),
            )
            .where(PRODUCT_INFO_CURRENT.c.lingxing_sku_code.is_not(None))
            .group_by(
                PRODUCT_INFO_CURRENT.c.source_account_ref,
                PRODUCT_INFO_CURRENT.c.lingxing_sku_code,
            )
            .subquery()
        )

    def _filtered_listing_statement(
        self,
        *,
        account_refs: frozenset[str],
        store_id: str | None,
        owner_ref: str | None,
        product_type: str | None,
        status: str | None,
        tag: str | None,
        archive_status: str | None = "",
        product_tag: str = "",
        custom_tag: str = "",
        lifecycle: str = "",
        grade: str = "",
        exact_filters: str = "",
        summary_filter: str,
        search_field: str,
        keyword: str,
        batch_values: str,
    ):
        owner_lookup = self._owner_lookup()
        # The current monitor row only contains a successfully published
        # observation. Read its ORIGINAL parsed fields from immutable RAW.
        monitor_raw_parsed = RawWalmartMonitorEvent.payload_json["final_observation"][
            "parsed_result"
        ]
        raw_strike_flag = func.jsonb_extract_path_text(monitor_raw_parsed, "hasStrikethrough")
        raw_hijack = func.coalesce(
            func.jsonb_extract_path_text(monitor_raw_parsed, "isHijacked"),
            func.jsonb_extract_path_text(monitor_raw_parsed, "is_hijacked"),
            func.jsonb_extract_path_text(monitor_raw_parsed, "otherSellersPresent"),
        )
        effective_title = func.coalesce(
            WalmartMonitorListingCurrent.title,
            ListingManagementCurrentMart.title,
        )
        effective_strike_price = case(
            (raw_strike_flag == "false", None),
            else_=func.coalesce(
                WalmartMonitorListingCurrent.strike_price_amount,
                ListingManagementCurrentMart.strike_price_amount,
            ),
        )
        effective_strike_currency = func.coalesce(
            WalmartMonitorListingCurrent.strike_price_currency_code,
            ListingManagementCurrentMart.strike_price_currency_code,
        )
        effective_sale_price = func.coalesce(
            WalmartMonitorListingCurrent.sale_price_amount,
            ListingManagementCurrentMart.sale_price_amount,
        )
        effective_sale_currency = func.coalesce(
            WalmartMonitorListingCurrent.sale_price_currency_code,
            ListingManagementCurrentMart.sale_price_currency_code,
        )
        effective_category = func.coalesce(
            WalmartMonitorListingCurrent.category,
            ListingManagementCurrentMart.category,
        )
        effective_buybox = func.coalesce(
            WalmartMonitorListingCurrent.buybox_status,
            ListingManagementCurrentMart.buybox_status,
        )
        effective_seller = func.coalesce(
            WalmartMonitorListingCurrent.walmart_seller,
            ListingManagementCurrentMart.walmart_seller,
        )
        effective_hijacked = case(
            (raw_hijack == "true", True),
            (raw_hijack == "false", False),
            else_=func.coalesce(
                WalmartMonitorListingCurrent.is_hijacked,
                ListingManagementCurrentMart.is_hijacked,
            ),
        )
        effective_rating = func.coalesce(
            WalmartMonitorListingCurrent.average_rating,
            ListingManagementCurrentMart.average_rating,
        )
        effective_review_count = func.coalesce(
            WalmartMonitorListingCurrent.review_count,
            ListingManagementCurrentMart.review_count,
        )
        effective_brand = func.coalesce(
            WalmartMonitorListingCurrent.brand,
            ListingManagementCurrentMart.brand,
        )
        # The locked table has priority when migration 0072 is installed.
        # Until then, the 5173 QA connection can continue showing a read-only
        # historical preview without attempting writes against production data.
        locked_table_name = self.session.execute(
            text("SELECT to_regclass('public.listing_wfs_first_stock_la_locked')::text")
        ).scalar()
        if isinstance(locked_table_name, str) and locked_table_name:
            first_wfs_available_date_la = (
                select(LISTING_WFS_LA_LOCKED.c.first_wfs_available_date_la)
                .where(
                    LISTING_WFS_LA_LOCKED.c.source_account_ref
                    == ListingManagementCurrentMart.source_account_ref,
                    LISTING_WFS_LA_LOCKED.c.store_id == ListingManagementCurrentMart.store_id,
                    LISTING_WFS_LA_LOCKED.c.item_id == ListingManagementCurrentMart.item_id,
                )
                .correlate(ListingManagementCurrentMart)
                .scalar_subquery()
            )
        else:
            first_wfs_available_date_la = (
                select(func.min(WalmartListingInventoryDailyFact.snapshot_date_la))
                .where(
                    WalmartListingInventoryDailyFact.source_account_ref
                    == ListingManagementCurrentMart.source_account_ref,
                    WalmartListingInventoryDailyFact.store_id
                    == ListingManagementCurrentMart.store_id,
                    WalmartListingInventoryDailyFact.item_id
                    == ListingManagementCurrentMart.item_id,
                    WalmartListingInventoryDailyFact.wfs_available_quantity >= 1,
                )
                .correlate(ListingManagementCurrentMart)
                .scalar_subquery()
            )
        # Manual stage is authoritative after a full refresh, but do not require a
        # migration on environments still using the old read-only database.
        manual_ready = self.session.scalar(
            text("SELECT to_regclass('public.biz_listing_lifecycle_manual_states')")
        )
        if manual_ready:
            manual = table(
                "biz_listing_lifecycle_manual_states",
                sql_column("source_account_ref", String()),
                sql_column("store_id", String()),
                sql_column("item_id", String()),
                sql_column("stage", String()),
            )
            manual_stage = (
                select(manual.c.stage)
                .where(
                    manual.c.source_account_ref == ListingManagementCurrentMart.source_account_ref,
                    manual.c.store_id == ListingManagementCurrentMart.store_id,
                    manual.c.item_id == ListingManagementCurrentMart.item_id,
                )
                .correlate(ListingManagementCurrentMart)
                .scalar_subquery()
            )
            effective_lifecycle = func.coalesce(
                manual_stage, ListingManagementCurrentMart.lifecycle_status
            )
        else:
            effective_lifecycle = ListingManagementCurrentMart.lifecycle_status
        statement = (
            select(
                ListingManagementCurrentMart,
                WalmartListingDimension.listing_start_source_raw,
                ListingWfsFirstStock.launch_date_cn,
                ListingWfsFirstStock.first_wfs_seen_at_utc,
                owner_lookup.c.owner_uid,
                owner_lookup.c.owner_name,
                owner_lookup.c.product_developer_uid,
                owner_lookup.c.product_developer_name,
                effective_title.label("effective_title"),
                effective_strike_price.label("effective_strike_price_amount"),
                effective_strike_currency.label("effective_strike_price_currency_code"),
                effective_sale_price.label("effective_sale_price_amount"),
                effective_sale_currency.label("effective_sale_price_currency_code"),
                effective_category.label("effective_category"),
                effective_buybox.label("effective_buybox_status"),
                effective_seller.label("effective_walmart_seller"),
                effective_hijacked.label("effective_is_hijacked"),
                effective_rating.label("effective_average_rating"),
                effective_review_count.label("effective_review_count"),
                effective_brand.label("effective_brand"),
                first_wfs_available_date_la.label("first_wfs_available_date_la"),
                monitor_raw_parsed.label("monitor_raw_parsed"),
                WalmartMonitorListingCurrent.observed_at.label("monitor_checked_at"),
                WalmartMonitorListingCurrent.monitor_source.label("monitor_source"),
                effective_lifecycle.label("effective_lifecycle_status"),
            )
            .outerjoin(
                WalmartListingDimension,
                and_(
                    WalmartListingDimension.source_account_ref
                    == ListingManagementCurrentMart.source_account_ref,
                    WalmartListingDimension.store_id == ListingManagementCurrentMart.store_id,
                    WalmartListingDimension.item_id == ListingManagementCurrentMart.item_id,
                ),
            )
            .outerjoin(
                ListingWfsFirstStock,
                and_(
                    ListingWfsFirstStock.source_account_ref
                    == ListingManagementCurrentMart.source_account_ref,
                    ListingWfsFirstStock.store_id == ListingManagementCurrentMart.store_id,
                    ListingWfsFirstStock.item_id == ListingManagementCurrentMart.item_id,
                    ListingWfsFirstStock.msku == ListingManagementCurrentMart.msku,
                ),
            )
            .outerjoin(
                owner_lookup,
                and_(
                    owner_lookup.c.source_account_ref
                    == ListingManagementCurrentMart.source_account_ref,
                    owner_lookup.c.lingxing_sku_code == ListingManagementCurrentMart.local_sku,
                ),
            )
            .outerjoin(
                WalmartMonitorListingCurrent,
                and_(
                    WalmartMonitorListingCurrent.source_account_ref
                    == ListingManagementCurrentMart.source_account_ref,
                    WalmartMonitorListingCurrent.store_id == ListingManagementCurrentMart.store_id,
                    WalmartMonitorListingCurrent.item_id == ListingManagementCurrentMart.item_id,
                ),
            )
            .outerjoin(
                RawWalmartMonitorEvent,
                RawWalmartMonitorEvent.id == WalmartMonitorListingCurrent.source_raw_event_id,
            )
            .where(ListingManagementCurrentMart.source_account_ref.in_(account_refs))
        )

        archive_status_values = _csv_values(archive_status)
        if archive_status_values:
            statement = statement.outerjoin(
                ListingArchiveState,
                ListingArchiveState.listing_id == ListingManagementCurrentMart.id,
            )

            archive_status_conditions = []
            if "archived" in archive_status_values:
                archive_status_conditions.append(ListingArchiveState.is_archived.is_(True))
            if "active" in archive_status_values:
                archive_status_conditions.append(
                    or_(
                        ListingArchiveState.listing_id.is_(None),
                        ListingArchiveState.is_archived.is_(False),
                    )
                )

            if archive_status_conditions:
                statement = statement.where(or_(*archive_status_conditions))

        store_values = _csv_values(store_id)
        if store_values:
            statement = statement.where(
                or_(
                    ListingManagementCurrentMart.store_id.in_(store_values),
                    ListingManagementCurrentMart.store_name.in_(store_values),
                )
            )

        owner_values = _csv_values(owner_ref)
        if owner_values:
            owner_display_value = func.coalesce(
                owner_lookup.c.owner_name,
                ListingManagementCurrentMart.owner_ref,
                owner_lookup.c.owner_uid,
            )
            statement = statement.where(
                or_(
                    owner_lookup.c.owner_uid.in_(owner_values),
                    owner_lookup.c.owner_name.in_(owner_values),
                    ListingManagementCurrentMart.owner_ref.in_(owner_values),
                    owner_display_value.in_(owner_values),
                )
            )

        product_type_values = _csv_values(product_type)
        if product_type_values:
            statement = statement.where(effective_category.in_(product_type_values))

        status_values = _csv_values(status)
        if status_values:
            status_conditions = []
            for item in status_values:
                if item == "启用":
                    status_conditions.append(ListingManagementCurrentMart.disabled_reason.is_(None))
                elif item == "停用":
                    status_conditions.append(
                        ListingManagementCurrentMart.disabled_reason.is_not(None)
                    )
                elif item == "在线":
                    status_conditions.append(
                        ListingManagementCurrentMart.listing_status.in_(
                            ["在线", "在售", "ONLINE", "PUBLISHED", "PUBLISH", "published"]
                        )
                    )
                elif item == "离线":
                    status_conditions.append(
                        ListingManagementCurrentMart.listing_status.in_(
                            ["离线", "UNPUBLISHED", "OFFLINE", "unpublished", "offline"]
                        )
                    )
                elif item == "拥有":
                    status_conditions.append(
                        effective_buybox.in_(["拥有", "PRIMARY", "primary", "WON", "WINNING"])
                    )
                elif item == "未拥有":
                    status_conditions.append(
                        effective_buybox.in_(["未拥有", "LOST", "NOT_OWNED", "secondary", "other"])
                    )
            if status_conditions:
                statement = statement.where(or_(*status_conditions))

        tag_values = _csv_values(tag)
        if tag_values:
            tag_text = cast(ListingManagementCurrentMart.tags_json, String)
            legacy_tag_conditions = [tag_text.ilike(f'%"{value}"%') for value in tag_values]

            db_tag_exists = exists(
                select(1)
                .select_from(ProductCustomTagAssignment)
                .join(ProductCustomTag, ProductCustomTag.id == ProductCustomTagAssignment.tag_id)
                .where(
                    ProductCustomTagAssignment.source_account_ref
                    == ListingManagementCurrentMart.source_account_ref,
                    ProductCustomTagAssignment.item_id == ListingManagementCurrentMart.item_id,
                    ProductCustomTag.deleted_at.is_(None),
                    ProductCustomTag.is_active.is_(True),
                    ProductCustomTag.name.in_(tag_values),
                )
            )

            statement = statement.where(or_(*legacy_tag_conditions, db_tag_exists))

        # Separate label dimensions. Never use the legacy mixed tag predicate here.
        product_tag_values = json.loads(product_tag) if product_tag else []
        if product_tag_values:
            statement = statement.where(
                or_(
                    *(
                        ListingManagementCurrentMart.product_tags_json.contains([{"label": value}])
                        for value in product_tag_values
                    )
                )
            )
        custom_tag_values = json.loads(custom_tag) if custom_tag else []
        if custom_tag_values:
            statement = statement.where(
                exists(
                    select(1)
                    .select_from(ProductCustomTagAssignment)
                    .join(
                        ProductCustomTag, ProductCustomTag.id == ProductCustomTagAssignment.tag_id
                    )
                    .where(
                        ProductCustomTagAssignment.source_account_ref
                        == ListingManagementCurrentMart.source_account_ref,
                        ProductCustomTagAssignment.item_id == ListingManagementCurrentMart.item_id,
                        ProductCustomTag.deleted_at.is_(None),
                        ProductCustomTag.is_active.is_(True),
                        ProductCustomTag.name.in_(custom_tag_values),
                    )
                )
            )
        lifecycle_values = _csv_values(lifecycle)
        if lifecycle_values:
            statement = statement.where(
                _listing_lifecycle_display(effective_lifecycle).in_(lifecycle_values)
            )
        grade_values = _csv_values(grade)
        if grade_values:
            statement = statement.where(
                _listing_grade_display(ListingManagementCurrentMart.product_grade).in_(grade_values)
            )

        if summary_filter == "online":
            statement = statement.where(
                func.coalesce(ListingManagementCurrentMart.wfs_available_quantity, 0) > 0
            )
        elif summary_filter == "listing_exception":
            statement = statement.where(
                _listing_exception_condition(
                    _listing_no_strike_condition(monitor_raw_parsed),
                    _listing_buybox_exception_condition(effective_buybox),
                    effective_hijacked,
                    ListingManagementCurrentMart.wfs_available_quantity,
                )
            )
        elif summary_filter == "offline":
            statement = statement.where(
                ListingManagementCurrentMart.listing_status.in_(
                    ["离线", "UNPUBLISHED", "OFFLINE", "unpublished", "offline"]
                )
            )
        elif summary_filter == "buybox":
            statement = statement.where(_listing_buybox_exception_condition(effective_buybox))
        elif summary_filter == "rating":
            statement = statement.where(_listing_rating_warning_condition(effective_rating))
        elif summary_filter == "resold":
            statement = statement.where(effective_hijacked.is_(True))
        elif summary_filter == "strike":
            statement = statement.where(_listing_no_strike_condition(monitor_raw_parsed))
        elif summary_filter == "disabled":
            statement = statement.where(ListingManagementCurrentMart.disabled_reason.is_not(None))

        normalized_keyword = keyword.strip()
        if normalized_keyword:
            column = LISTING_SEARCH_COLUMNS.get(
                search_field, ListingManagementCurrentMart.local_sku
            )
            like_value = f"%{normalized_keyword}%"
            if search_field == "title":
                statement = statement.where(
                    or_(
                        ListingManagementCurrentMart.local_name.ilike(like_value),
                        effective_title.ilike(like_value),
                    )
                )
            else:
                statement = statement.where(column.ilike(like_value))

        batch_filter_values = _csv_values(batch_values)
        if batch_filter_values:
            statement = statement.where(
                or_(
                    ListingManagementCurrentMart.local_sku.in_(batch_filter_values),
                    ListingManagementCurrentMart.msku.in_(batch_filter_values),
                    ListingManagementCurrentMart.item_id.in_(batch_filter_values),
                )
            )

        for field, values in parse_exact_filters(exact_filters).items():
            facet = listing_facet(
                statement.selected_columns,
                field,
                _listing_exception_condition,
                _listing_buybox_exception_condition,
                _listing_no_strike_condition,
            )
            statement = statement.where(facet_predicate(facet, values))

        return statement

    def get_listing_by_id(
        self,
        *,
        listing_id: str,
        account_refs: frozenset[str],
    ) -> ListingManagementCurrentMart | None:
        try:
            listing_uuid = UUID(str(listing_id))
        except ValueError:
            return None
        return self.session.scalar(
            select(ListingManagementCurrentMart).where(
                ListingManagementCurrentMart.id == listing_uuid,
                ListingManagementCurrentMart.source_account_ref.in_(account_refs),
            )
        )

    def get_gpt_analysis_link(
        self,
        *,
        listing_id: UUID,
    ) -> ListingGptAnalysisLink | None:
        return self.session.scalar(
            select(ListingGptAnalysisLink).where(ListingGptAnalysisLink.listing_id == listing_id)
        )

    def upsert_gpt_analysis_link(
        self,
        *,
        listing: ListingManagementCurrentMart,
        keyword_analysis_url: str,
        ad_analysis_url: str,
        actor_ref: str,
    ) -> ListingGptAnalysisLink:
        link = self.get_gpt_analysis_link(listing_id=listing.id)
        if link is None:
            link = ListingGptAnalysisLink(
                listing_id=listing.id,
                source_account_ref=listing.source_account_ref,
                store_id=listing.store_id,
                item_id=listing.item_id,
                msku=listing.msku,
                updated_by=actor_ref,
            )
            self.session.add(link)

        link.source_account_ref = listing.source_account_ref
        link.store_id = listing.store_id
        link.item_id = listing.item_id
        link.msku = listing.msku
        link.keyword_analysis_url = keyword_analysis_url.strip()
        link.ad_analysis_url = ad_analysis_url.strip()
        link.updated_by = actor_ref
        self.session.commit()
        self.session.refresh(link)
        return link

    def archive_status_filter_options(
        self,
        account_refs: frozenset[str],
    ) -> list[dict[str, object]]:
        table_name = ListingManagementCurrentMart.__tablename__
        refs = sorted(account_refs)
        params: dict[str, object] = {}
        account_filter_sql = ""

        if refs:
            placeholders: list[str] = []
            for index, account_ref in enumerate(refs):
                key = f"account_ref_{index}"
                placeholders.append(f":{key}")
                params[key] = account_ref
            account_filter_sql = f"where m.source_account_ref in ({', '.join(placeholders)})"

        row = (
            self.session.execute(
                text(
                    f"""
                select
                    coalesce(
                        sum(
                            case
                                when coalesce(s.is_archived, false) = false
                                then 1
                                else 0
                            end
                        ),
                        0
                    ) as active_count,
                    coalesce(
                        sum(
                            case
                                when coalesce(s.is_archived, false) = true
                                then 1
                                else 0
                            end
                        ),
                        0
                    ) as archived_count
                from {table_name} m
                left join listing_archive_states s on s.listing_id = m.id
                {account_filter_sql}
                """
                ),
                params,
            )
            .mappings()
            .one()
        )

        return [
            {
                "value": "active",
                "label": "未归档",
                "count": int(row["active_count"] or 0),
            },
            {
                "value": "archived",
                "label": "已归档",
                "count": int(row["archived_count"] or 0),
            },
        ]

    def archive_states_for_listing_rows(
        self,
        rows: Sequence[ListingManagementCurrentMart | ListingManagementRowProjection],
    ) -> dict[str, ListingArchiveState]:
        listing_ids = [row.id for row in rows]
        if not listing_ids:
            return {}

        table_exists = self.session.execute(
            text("select to_regclass(:table_name)"),
            {"table_name": "public.listing_archive_states"},
        ).scalar_one_or_none()
        if table_exists is None:
            return {}

        states = self.session.scalars(
            select(ListingArchiveState).where(ListingArchiveState.listing_id.in_(listing_ids))
        ).all()
        return {str(state.listing_id): state for state in states}

    def set_listing_archive_state(
        self,
        *,
        listing: ListingManagementCurrentMart,
        archived: bool,
        actor_ref: str,
        archive_reason: str | None = None,
    ) -> ListingArchiveState:
        from uuid import uuid4

        from app.modules.data_pages.lifecycle_manual import EDITABLE_STAGES

        listing = self.session.scalar(
            select(ListingManagementCurrentMart)
            .where(
                ListingManagementCurrentMart.id == listing.id,
                ListingManagementCurrentMart.source_account_ref == listing.source_account_ref,
                ListingManagementCurrentMart.store_id == listing.store_id,
                ListingManagementCurrentMart.item_id == listing.item_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if listing is None:
            raise ValueError("Listing 不存在或无权访问")
        state = self.session.scalar(
            select(ListingArchiveState)
            .where(ListingArchiveState.listing_id == listing.id)
            .with_for_update()
        )
        if state is None:
            state = ListingArchiveState(
                listing_id=listing.id,
                source_account_ref=listing.source_account_ref,
                store_id=listing.store_id,
                item_id=listing.item_id,
                msku=listing.msku,
            )
            self.session.add(state)
        elif (state.source_account_ref, state.store_id, state.item_id) != (
            listing.source_account_ref,
            listing.store_id,
            listing.item_id,
        ):
            raise ValueError("ARCHIVE_SCOPE_MISMATCH")

        now = datetime.now(UTC)
        was_archived = bool(state.is_archived)
        previous = listing.lifecycle_status
        previous_grade = listing.product_grade
        params = {
            "account": listing.source_account_ref,
            "store": listing.store_id,
            "item": listing.item_id,
        }
        state.source_account_ref = listing.source_account_ref
        state.store_id = listing.store_id
        state.item_id = listing.item_id
        state.msku = listing.msku
        state.is_archived = archived
        state.updated_at = now
        if archived:
            state.archive_reason = archive_reason
            # Do not lose the original archive boundary on a repeated request.
            if not was_archived or state.archived_at is None:
                state.archived_at = now
                state.archived_by = actor_ref
            listing.lifecycle_status = "已归档"
            listing.product_grade = None
        else:
            if was_archived or state.restored_at is None or previous == "已归档":
                prior_restore = state.restored_at
                if (
                    prior_restore is not None
                    and state.archived_at is not None
                    and prior_restore >= state.archived_at
                ):
                    prior_restore = None
                if previous == "已归档":
                    # Restore a real previous stage, never invent one for historical data.
                    # Current manual override remains authoritative unless clearance is active.
                    active_clearance = self.session.scalar(
                        text("""
                        SELECT EXISTS (SELECT 1 FROM biz_clearance_applications
                        WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
                          AND status='running')
                    """),
                        params,
                    )
                    manual = self.session.scalar(
                        text("""
                        SELECT stage FROM biz_listing_lifecycle_manual_states
                        WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
                    """),
                        params,
                    )
                    prior = None
                    if state.archived_at is not None:
                        prior = self.session.scalar(
                            text("""
                            SELECT previous_stage FROM biz_listing_lifecycle_manual_history
                            WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
                              AND new_stage='已归档' AND changed_at<=:archived_at
                              AND (CAST(:restored_at AS timestamptz) IS NULL
                               OR changed_at>:restored_at)
                            ORDER BY changed_at DESC,id DESC LIMIT 1
                        """),
                            {
                                **params,
                                "archived_at": state.archived_at,
                                "restored_at": prior_restore,
                            },
                        )
                    if active_clearance:
                        listing.lifecycle_status = "清货期"
                    elif manual in EDITABLE_STAGES:
                        listing.lifecycle_status = manual
                    elif prior in EDITABLE_STAGES:
                        listing.lifecycle_status = prior
                    else:
                        # Unknown historical launch stays unclassified until the real
                        # engine has evidence or the owner approves the fallback rule.
                        listing.lifecycle_status = None
                    listing.product_grade = None
                state.restored_at = now
                state.restored_by = actor_ref
        if (
            previous != listing.lifecycle_status or previous_grade != listing.product_grade
        ) and listing.lifecycle_status is not None:
            self.session.execute(
                text("""
                INSERT INTO biz_listing_lifecycle_manual_history
                  (id,source_account_ref,store_id,item_id,listing_id,msku,
                   previous_stage,new_stage,reason,actor_ref,changed_at)
                VALUES (:id,:account,:store,:item,:listing,:msku,
                         :previous,:stage,:reason,:actor,:at)
            """),
                {
                    **params,
                    "id": uuid4(),
                    "listing": listing.id,
                    "msku": listing.msku,
                    "previous": previous,
                    "stage": listing.lifecycle_status,
                    "reason": ("LISTING_ARCHIVE" if archived else "LISTING_ARCHIVE_RESTORED")
                    + ";previous_grade="
                    + str(previous_grade or "none"),
                    "actor": actor_ref,
                    "at": now,
                },
            )
        self.session.commit()
        self.session.refresh(state)
        return state


class ListingTagRepository:
    """Write boundary for Listing custom tags and item assignments."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _is_tag_table_missing(exc: ProgrammingError) -> bool:
        message = str(exc).lower()
        mentions_tag_table = (
            "product_custom_tags" in message or "product_custom_tag_assignments" in message
        )
        return mentions_tag_table and (
            "undefinedtable" in message or "does not exist" in message or "no such table" in message
        )

    def _rollback_if_tag_table_missing(self, exc: ProgrammingError) -> bool:
        if self._is_tag_table_missing(exc):
            self.session.rollback()
            return True
        return False

    def list_tags(self, *, account_refs: frozenset[str]) -> list[tuple[ProductCustomTag, int]]:
        if not account_refs:
            return []

        usage = (
            select(
                ProductCustomTagAssignment.tag_id.label("tag_id"),
                func.count().label("usage"),
            )
            .where(ProductCustomTagAssignment.source_account_ref.in_(account_refs))
            .group_by(ProductCustomTagAssignment.tag_id)
            .subquery()
        )

        try:
            rows = self.session.execute(
                select(ProductCustomTag, func.coalesce(usage.c.usage, 0))
                .outerjoin(usage, usage.c.tag_id == ProductCustomTag.id)
                .where(
                    ProductCustomTag.deleted_at.is_(None),
                    ProductCustomTag.is_active.is_(True),
                )
                .order_by(ProductCustomTag.sort_order.asc(), ProductCustomTag.created_at.asc())
            ).all()
        except ProgrammingError as exc:
            if self._rollback_if_tag_table_missing(exc):
                return []
            raise

        return [(tag, int(count or 0)) for tag, count in rows]

    def create_tag(self, *, name: str, color: str, sort_order: int = 0) -> ProductCustomTag:
        normalized_name = name.strip()
        self._raise_if_duplicate_name(normalized_name)

        tag = ProductCustomTag(
            name=normalized_name,
            color=color.strip(),
            sort_order=sort_order,
            is_active=True,
        )
        self.session.add(tag)
        self.session.commit()
        self.session.refresh(tag)
        return tag

    def update_tag(
        self,
        *,
        tag_id: str,
        name: str | None,
        color: str | None,
        sort_order: int | None,
        is_active: bool | None,
    ) -> ProductCustomTag:
        tag = self._get_tag_or_raise(tag_id)

        if name is not None:
            normalized_name = name.strip()
            self._raise_if_duplicate_name(normalized_name, except_id=tag.id)
            tag.name = normalized_name
        if color is not None:
            tag.color = color.strip()
        if sort_order is not None:
            tag.sort_order = sort_order
        if is_active is not None:
            tag.is_active = is_active

        tag.updated_at = datetime.now()
        self.session.commit()
        self.session.refresh(tag)
        return tag

    def delete_tag(self, *, tag_id: str) -> None:
        tag = self._get_tag_or_raise(tag_id)
        self.session.execute(
            delete(ProductCustomTagAssignment).where(ProductCustomTagAssignment.tag_id == tag.id)
        )
        self.session.delete(tag)
        self.session.commit()

    def batch_set_tags(
        self,
        *,
        account_refs: frozenset[str],
        listing_ids: list[str],
        tag_ids: list[str],
        tag_values: list[str],
        mode: str,
    ) -> tuple[int, int]:
        requested_listing_ids = {self._uuid(value) for value in listing_ids}
        listings = self.session.execute(
            select(
                ListingManagementCurrentMart.id,
                ListingManagementCurrentMart.source_account_ref,
                ListingManagementCurrentMart.item_id,
            ).where(
                ListingManagementCurrentMart.id.in_(requested_listing_ids),
                ListingManagementCurrentMart.source_account_ref.in_(account_refs),
            )
        ).all()

        # Batch writes are all-or-nothing. Silently updating the authorized
        # subset would disclose object existence and hide cross-account input.
        if {listing.id for listing in listings} != requested_listing_ids:
            raise PermissionError("Listing 不存在或无权访问")

        tags = self._resolve_tags(tag_ids=tag_ids, tag_values=tag_values)
        if not tags:
            return len(listings), 0

        resolved_tag_ids = [tag.id for tag in tags]

        if mode == "replace":
            for _, source_account_ref, item_id in listings:
                self.session.execute(
                    delete(ProductCustomTagAssignment).where(
                        ProductCustomTagAssignment.source_account_ref == source_account_ref,
                        ProductCustomTagAssignment.item_id == item_id,
                    )
                )
                for tag_id in resolved_tag_ids:
                    self.session.add(
                        ProductCustomTagAssignment(
                            tag_id=tag_id,
                            source_account_ref=source_account_ref,
                            item_id=item_id,
                        )
                    )

        elif mode == "remove":
            for _, source_account_ref, item_id in listings:
                self.session.execute(
                    delete(ProductCustomTagAssignment).where(
                        ProductCustomTagAssignment.source_account_ref == source_account_ref,
                        ProductCustomTagAssignment.item_id == item_id,
                        ProductCustomTagAssignment.tag_id.in_(resolved_tag_ids),
                    )
                )

        else:
            for _, source_account_ref, item_id in listings:
                existing_tag_ids = set(
                    self.session.scalars(
                        select(ProductCustomTagAssignment.tag_id).where(
                            ProductCustomTagAssignment.source_account_ref == source_account_ref,
                            ProductCustomTagAssignment.item_id == item_id,
                            ProductCustomTagAssignment.tag_id.in_(resolved_tag_ids),
                        )
                    ).all()
                )
                for tag_id in resolved_tag_ids:
                    if tag_id in existing_tag_ids:
                        continue
                    self.session.add(
                        ProductCustomTagAssignment(
                            tag_id=tag_id,
                            source_account_ref=source_account_ref,
                            item_id=item_id,
                        )
                    )

        self.session.commit()
        return len(listings), len(tags)

    def tags_for_listing_rows(self, rows: Sequence[object]) -> dict[tuple[str, str], list[str]]:
        identities = {
            (str(row.source_account_ref), str(row.item_id))
            for row in rows
            if getattr(row, "source_account_ref", None) and getattr(row, "item_id", None)
        }
        if not identities:
            return {}

        account_refs = sorted({account_ref for account_ref, _ in identities})
        item_ids = sorted({item_id for _, item_id in identities})

        result: dict[tuple[str, str], list[str]] = {identity: [] for identity in identities}

        try:
            tag_rows = self.session.execute(
                select(
                    ProductCustomTagAssignment.source_account_ref,
                    ProductCustomTagAssignment.item_id,
                    ProductCustomTag.name,
                )
                .join(ProductCustomTag, ProductCustomTag.id == ProductCustomTagAssignment.tag_id)
                .where(
                    ProductCustomTagAssignment.source_account_ref.in_(account_refs),
                    ProductCustomTagAssignment.item_id.in_(item_ids),
                    ProductCustomTag.deleted_at.is_(None),
                    ProductCustomTag.is_active.is_(True),
                )
                .order_by(ProductCustomTag.sort_order.asc(), ProductCustomTag.created_at.asc())
            ).all()
        except ProgrammingError as exc:
            if self._rollback_if_tag_table_missing(exc):
                return result
            raise

        for source_account_ref, item_id, name in tag_rows:
            key = (str(source_account_ref), str(item_id))
            if key in result:
                result[key].append(str(name))

        return result

    def _resolve_tags(self, *, tag_ids: list[str], tag_values: list[str]) -> list[ProductCustomTag]:
        tags: list[ProductCustomTag] = []
        seen: set[UUID] = set()

        uuid_values = [self._uuid(value) for value in tag_ids if value.strip()]
        if uuid_values:
            for tag in self.session.scalars(
                select(ProductCustomTag).where(
                    ProductCustomTag.id.in_(uuid_values),
                    ProductCustomTag.deleted_at.is_(None),
                    ProductCustomTag.is_active.is_(True),
                )
            ):
                if tag.id not in seen:
                    seen.add(tag.id)
                    tags.append(tag)

        for value in tag_values:
            name = value.strip()
            if not name:
                continue
            tag = self._find_tag_by_name(name)
            if tag is None:
                tag = ProductCustomTag(
                    name=name[:16],
                    color="#1677FF",
                    sort_order=0,
                    is_active=True,
                )
                self.session.add(tag)
                self.session.flush()
            if tag.id not in seen:
                seen.add(tag.id)
                tags.append(tag)

        return tags

    def _find_tag_by_name(self, name: str) -> ProductCustomTag | None:
        return self.session.scalar(
            select(ProductCustomTag).where(
                func.lower(ProductCustomTag.name) == name.strip().lower(),
                ProductCustomTag.deleted_at.is_(None),
            )
        )

    def _raise_if_duplicate_name(self, name: str, except_id: UUID | None = None) -> None:
        statement = select(ProductCustomTag).where(
            func.lower(ProductCustomTag.name) == name.strip().lower(),
            ProductCustomTag.deleted_at.is_(None),
        )
        if except_id is not None:
            statement = statement.where(ProductCustomTag.id != except_id)

        if self.session.scalar(statement) is not None:
            raise ValueError("LISTING_TAG_NAME_DUPLICATED")

    def _get_tag_or_raise(self, tag_id: str) -> ProductCustomTag:
        tag = self.session.get(ProductCustomTag, self._uuid(tag_id))
        if tag is None or tag.deleted_at is not None:
            raise ValueError("LISTING_TAG_NOT_FOUND")
        return tag

    @staticmethod
    def _uuid(value: str) -> UUID:
        try:
            return UUID(str(value))
        except ValueError as exc:
            raise ValueError("INVALID_UUID") from exc
