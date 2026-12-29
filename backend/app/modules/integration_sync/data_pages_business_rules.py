from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from typing import Any, Iterable, Mapping
from uuid import uuid4

from sqlalchemy import text

from app.core.config import AppEnvironment, get_settings
from app.db.session import get_session_factory
from app.modules.integration_sync.catalog import IntegrationCatalogService
from app.modules.integration_sync.data_pages_mart_invariants import DataPagesMartInvariantError
from app.modules.integration_sync.data_pages_sample_isolation import (
    VERIFIED_SAMPLE_EVIDENCE_FIELDS,
    SampleIsolation,
    active_sample_scope_sql,
)
from app.modules.integration_sync.data_pages_real_sync import (
    AUTHORIZED_ENV,
    RUNNER_VERSION,
    WALMART_PLATFORM_CODE,
    WALMART_PLATFORM_CODE_INT,
    DataPagesRealSyncError,
    DataPagesRealSyncRunner as BaseDataPagesRealSyncRunner,
    DataPagesRealSyncSummary,
    _decimal,
    _field,
    _nested_first,
    _now,
    _order_purchase_date_la,
    _row_count,
    _safe_scope,
    _timestamps,
    data_pages_client,
    notify_listing_inventory_synced,
    parse_args,
)

from app.modules.business_rules.constants import DEFAULT_STORE_COMMISSION_RATE

LA_TZ = ZoneInfo("America/Los_Angeles")
CHINA_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
SAMPLE_RULE_VERSION = "candidate-unverified-v5"
HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION = "zero-total-provider-status-strict-triple-v3"
VERIFIED_SAMPLE_RULE_VERSION = "provider-verified-sample-v5"
CANCELLED_VERIFIED_SAMPLE_RULE_VERSION = "provider-verified-cancelled-v1"
REFUND_RULE_VERSION = "provider-completed-origin-date-v2"
BUSINESS_RULE_RUNNER_VERSION = f"{RUNNER_VERSION}+business-rules-1"

VERIFIED_SAMPLE_REQUIRED_FIELDS = frozenset(
    {
        "source_order_id",
        "platform_order_no",
        "store_id",
        "platform_code",
        "source_order_line_id",
        "item_id",
        "msku",
        "local_sku",
        "quantity",
        "unit_price_amount",
        "unit_price_currency_code",
        "order_total_amount",
        "order_total_currency_code",
    }
)


def _sample_evidence_missing(values: Mapping[str, object]) -> bool:
    return any(
        values.get(field) is None
        or (isinstance(values.get(field), str) and not str(values[field]).strip())
        for field in VERIFIED_SAMPLE_REQUIRED_FIELDS
    )


def _sample_evidence_changed(prior: Mapping[str, object], observed: Mapping[str, object]) -> bool:
    return any(prior.get(field) != observed.get(field) for field in VERIFIED_SAMPLE_EVIDENCE_FIELDS)


def _verified_sample_cancellation_only(
    prior: Mapping[str, object],
    observed: Mapping[str, object],
    order_status_raw: object,
) -> bool:
    """Revoke only on explicit provider cancellation of the same verified line."""
    status = str(order_status_raw).strip().lower()
    cancel_time = _decimal(observed.get("cancel_time_raw"))
    explicit_cancel = status in {"7", "cancelled", "canceled"} or (
        cancel_time is not None and cancel_time.is_finite() and cancel_time > 0
    )
    return (
        explicit_cancel
        and observed.get("is_cancelled") is True
        and not _sample_evidence_missing(observed)
        and observed.get("order_total_amount") == Decimal("0")
        and all(
            prior.get(field) == observed.get(field)
            for field in VERIFIED_SAMPLE_EVIDENCE_FIELDS
            if field not in {"cancel_time_raw", "is_cancelled"}
        )
    )


def _sample_window_china(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0, 0, 0), tzinfo=LA_TZ)
    end = datetime.combine(day, time(23, 59, 59), tzinfo=LA_TZ)
    return start.astimezone(CHINA_TZ), end.astimezone(CHINA_TZ)


def _sample_window_epoch(day: date, *, end: bool) -> int:
    start_at, end_at = _sample_window_china(day)
    return int((end_at if end else start_at).timestamp())


def _has_cancel_time(cancel_time_raw: object | None) -> bool:
    if cancel_time_raw is None:
        return False
    text_value = str(cancel_time_raw).strip()
    if not text_value:
        return False
    numeric_value = _decimal(text_value)
    if numeric_value is not None:
        return numeric_value != Decimal("0")
    return True


def _is_sample_cancelled(
    order_status_raw: object | None,
    cancel_time_raw: object | None,
) -> bool:
    status = str(order_status_raw).strip() if order_status_raw is not None else ""
    # A nonzero cancellation time must not be ignored merely because a
    # non-cancelled provider status is also present.
    return status.lower() in {"7", "cancelled", "canceled"} or _has_cancel_time(cancel_time_raw)


def _is_valid_sample(
    order_total: Decimal | None,
    cancel_time_raw: object | None,
    order_status_raw: object | None = None,
) -> bool:
    return order_total == Decimal("0") and not _is_sample_cancelled(
        order_status_raw,
        cancel_time_raw,
    )


def _refund_amounts(
    unit_sales_amount: Decimal,
    quantity: Decimal,
    commission_rate: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    gross = unit_sales_amount * quantity
    commission = gross * commission_rate
    return gross, commission, gross - commission


class DataPagesRealSyncRunner(BaseDataPagesRealSyncRunner):
    """Production DATA-PAGES runner with approved SZZSBJ business rules."""

    def execute(self) -> DataPagesRealSyncSummary:
        if self.client is None:
            raise DataPagesRealSyncError("DATA_PAGES_REAL_SYNC_CLIENT_REQUIRED")
        try:
            stores = self._fetch_offset_all(
                "seller_list_multi_platform",
                self._seller_body,
                minimum_page_size=20,
            )
            self.store_ids = tuple(
                value
                for value in dict.fromkeys(_field(row, "store_id", "sid") for row in stores)
                if value
            )
            if not self.store_ids:
                raise DataPagesRealSyncError("DATA_PAGES_NO_WALMART_STORES")

            advertisers = self._fetch_page_all(
                "walmart_advertiser_list",
                self._advertiser_body,
            )
            self.advertiser_ids = tuple(
                value
                for value in dict.fromkeys(
                    _field(row, "advertiserId", "advertiser_id") for row in advertisers
                )
                if value
            )
            listings = self._fetch_offset_all("walmart_listing_list", self._listing_body)

            sales_rows: list[dict[str, Any]] = []
            for result_type in (1, 2, 3):
                rows = self._fetch_page_all(
                    "sale_stat_page_list",
                    lambda page, size, result_type=result_type: self._sale_stat_body(
                        page,
                        size,
                        result_type,
                    ),
                    body_suffix=f"result_type={result_type}",
                )
                sales_rows.extend({**row, "_result_type": result_type} for row in rows)

            orders = self._fetch_offset_all(
                "order_v2_list",
                self._order_body,
                minimum_page_size=20,
            )
            sample_candidates = self._fetch_offset_all(
                "order_v2_list",
                self._sample_order_body,
                minimum_page_size=20,
            )
            refunds = self._fetch_return_all()

            # Only the three task-center reports can publish an ad day. A legacy
            # all-in-one replay must not replace SB/SV with a partial SP snapshot.
            self.summary.skipped_interfaces.append("ads:managed_by_task_center")

            self.summary.store_rows = self._write_stores(stores)
            self.summary.advertiser_rows = self._write_advertisers(advertisers)
            self.summary.listing_rows = self._write_listings(listings)
            self.summary.sales_rows = self._write_sales(sales_rows)
            self.summary.order_rows = self._write_orders(orders)
            self._write_sample_orders(sample_candidates)
            self.summary.refund_rows = self._write_refunds(refunds)

            self.summary.order_unresolved_rows = self._resolve_order_items()
            self._resolve_sample_items()
            self.summary.refund_unresolved_rows = self._resolve_refund_items()
            self._reprice_refunds()

            self.summary.mart_daily_sales_rows = self._refresh_daily_sales_mart()
            self.summary.mart_order_profit_rows = self._refresh_order_profit_mart()
            self.summary.mart_listing_rows = self._refresh_listing_mart()
            self.session.commit()
            notify_listing_inventory_synced(self.session, self.summary.listing_rows)
            return self.summary
        except Exception:
            self.session.rollback()
            raise

    def _sample_order_body(self, offset: int, size: int) -> dict[str, Any]:
        return {
            "date_type": "global_purchase_time",
            "start_time": _sample_window_epoch(self.business_date, end=False),
            "end_time": _sample_window_epoch(self.business_date, end=True),
            "offset": offset,
            "length": size,
            "platform_code": [WALMART_PLATFORM_CODE_INT],
            "store_id": list(self.store_ids),
        }

    # YC00512_OWNER_APPROVED_SAMPLE_HOTFIX_V1
    def _hotfix_unique_sample_item_id(
        self,
        store_id: str | None,
        msku: str | None,
        local_sku: str | None,
    ) -> str | None:
        """Resolve a unique Listing identity; SaleStat may legitimately omit samples.

        Reject any conflicting same-day SaleStat identity instead of guessing
        from SKU or silently merging products.
        """
        if not store_id or not msku or not local_sku:
            return None
        row = (
            self.session.execute(
                text(
                    "select "
                    "(select count(distinct item_id) from dim_walmart_listings "
                    "where source_account_ref=:account and store_id=:store "
                    "and trim(msku)=:msku and trim(local_sku)=:local_sku "
                    "and item_id is not null) listing_count, "
                    "(select min(item_id) from dim_walmart_listings "
                    "where source_account_ref=:account and store_id=:store "
                    "and trim(msku)=:msku and trim(local_sku)=:local_sku "
                    "and item_id is not null) listing_id, "
                    "(select count(distinct item_id) from fact_walmart_sales_item_daily "
                    "where source_account_ref=:account and business_date_la=:day "
                    "and store_id=:store and trim(msku)=:msku "
                    "and allocation_status='direct' and item_id is not null) sales_count, "
                    "(select min(item_id) from fact_walmart_sales_item_daily "
                    "where source_account_ref=:account and business_date_la=:day "
                    "and store_id=:store and trim(msku)=:msku "
                    "and allocation_status='direct' and item_id is not null) sales_id"
                ),
                {
                    "account": self.source_account_ref,
                    "day": self.business_date,
                    "store": store_id,
                    "msku": msku.strip(),
                    "local_sku": local_sku.strip(),
                },
            )
            .mappings()
            .one()
        )
        if int(row["listing_count"]) == 1 and (
            int(row["sales_count"]) == 0
            or (int(row["sales_count"]) == 1 and row["listing_id"] == row["sales_id"])
        ):
            return str(row["listing_id"])
        return None

    def _write_sample_orders(self, rows: Iterable[dict[str, Any]]) -> int:
        """Refresh unverified candidates while protecting provider-confirmed facts."""

        isolation: SampleIsolation | None = getattr(self, "_sample_isolation", None)
        refresh_started_at = _now()
        unsupported_verified = int(
            self.session.execute(
                text(
                    "select count(*) from fact_walmart_sample_order_items "
                    "where source_account_ref=:account and business_date_utc_minus_7=:day "
                    "and is_valid_sample=true and sample_rule_version not in "
                    "(:historical_rule,:verified_rule,'owner-approved-raw-zero-full-discount-v1')"
                ),
                {
                    "account": self.source_account_ref,
                    "day": self.business_date,
                    "historical_rule": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                    "verified_rule": VERIFIED_SAMPLE_RULE_VERSION,
                },
            ).scalar_one()
        )
        if unsupported_verified:
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SAMPLE_RULE_VERSION_UNSUPPORTED",
                business_date=self.business_date,
            )
        # Refresh candidates only. Retain revoked verified lines as durable
        # cancellation evidence, even if later provider pages omit them.
        self.session.execute(
            text(
                "delete from fact_walmart_sample_order_items "
                "where source_account_ref=:account and business_date_utc_minus_7=:day "
                "and is_valid_sample=false and sample_rule_version<>:cancelled_rule"
            ),
            {
                "account": self.source_account_ref,
                "day": self.business_date,
                "cancelled_rule": CANCELLED_VERIFIED_SAMPLE_RULE_VERSION,
            },
        )
        # An approval survives only an identical non-cancelled provider replay.
        verified_unchanged = (
            "fact_walmart_sample_order_items.is_valid_sample=true "
            "and fact_walmart_sample_order_items.sample_rule_version in "
            "(:historical_rule,:verified_rule) "
            "and excluded.is_cancelled=false "
            "and fact_walmart_sample_order_items.store_id is not distinct from excluded.store_id "
            "and fact_walmart_sample_order_items.source_order_id is not distinct from excluded.source_order_id "
            "and fact_walmart_sample_order_items.business_date_utc_minus_7 is not distinct from excluded.business_date_utc_minus_7 "
            "and fact_walmart_sample_order_items.platform_code is not distinct from excluded.platform_code "
            "and fact_walmart_sample_order_items.source_order_line_id is not distinct from excluded.source_order_line_id "
            "and fact_walmart_sample_order_items.item_id is not distinct from excluded.item_id "
            "and fact_walmart_sample_order_items.msku is not distinct from excluded.msku "
            "and fact_walmart_sample_order_items.local_sku is not distinct from excluded.local_sku "
            "and fact_walmart_sample_order_items.quantity is not distinct from excluded.quantity "
            "and fact_walmart_sample_order_items.unit_price_amount is not distinct from excluded.unit_price_amount "
            "and fact_walmart_sample_order_items.unit_price_currency_code is not distinct from excluded.unit_price_currency_code "
            "and fact_walmart_sample_order_items.order_total_amount is not distinct from excluded.order_total_amount "
            "and fact_walmart_sample_order_items.order_total_currency_code is not distinct from excluded.order_total_currency_code "
            "and fact_walmart_sample_order_items.cancel_time_raw is not distinct from excluded.cancel_time_raw"
        )
        count = 0
        for row in rows:
            order_total = _decimal(_nested_first(row, "transaction_info", "order_total_amount"))
            cancel_time_raw = _field(row, "cancel_time") or _nested_text(
                row,
                "platform_info",
                "cancel_time",
            )
            order_status_raw = _field(row, "status")
            is_cancelled = _is_sample_cancelled(order_status_raw, cancel_time_raw)
            platform_code = (
                _field(row, "platform_code")
                or _nested_text(row, "platform_info", "platform_code")
                or WALMART_PLATFORM_CODE
            )
            source_order_id = _field(row, "global_order_no", "order_id")
            store_id = _field(row, "store_id")
            store_name = _field(row, "store_name")
            currency_code = _field(row, "amount_currency") or "USD"
            item_rows = row.get("item_info") if isinstance(row.get("item_info"), list) else []

            purchase_date = _order_purchase_date_la(row.get("global_purchase_time"))
            if purchase_date != self.business_date:
                raise DataPagesRealSyncError("DATA_PAGES_SAMPLE_PURCHASE_DATE_MISMATCH")
            if not item_rows:
                self.summary.sample_unresolved_rows += 1
                continue
            for item in item_rows:
                if not isinstance(item, dict):
                    continue
                item_price = _decimal(item.get("item_price_amount"))
                discount = _decimal(item.get("discount_amount"))
                full_discount = (
                    item_price is not None
                    and item_price > 0
                    and discount is not None
                    and abs(discount) >= item_price - Decimal("0.01")
                )
                if isolation is not None:
                    raw_order = _field(item, "platform_order_no") or _field(
                        row, "platform_order_no", "reference_no", "referenceNo"
                    )
                    raw_line = _field(item, "order_item_no", "global_item_no", "id")
                    raw_quantity = _decimal(item.get("quantity"))
                    raw_price = _decimal(item.get("unit_price_amount"))
                    if raw_price is None and raw_quantity == Decimal("1"):
                        raw_price = item_price
                    isolation.note_raw(
                        {
                            "business_date_utc_minus_7": purchase_date,
                            "source_order_id": source_order_id,
                            "platform_order_no": raw_order,
                            "store_id": store_id,
                            "platform_code": platform_code,
                            "source_order_line_id": raw_line,
                            "item_id": _field(item, "item_id", "platform_product_id"),
                            "msku": _field(item, "msku"),
                            "local_sku": _field(item, "local_sku", "sku"),
                            "quantity": raw_quantity,
                            "unit_price_amount": raw_price,
                            "unit_price_currency_code": (
                                _field(item, "unit_price_currency_code", "currency")
                                or currency_code
                            ),
                            "order_total_amount": order_total,
                            "order_total_currency_code": currency_code,
                            "cancel_time_raw": cancel_time_raw,
                            "is_cancelled": is_cancelled,
                        },
                        _field(item, "global_item_no"),
                    )
                if order_total != Decimal("0"):
                    # A previously verified zero-paid line cannot silently
                    # disappear when a provider replays it as a paid order.
                    prior_order_no = _field(item, "platform_order_no") or _field(
                        row, "platform_order_no", "reference_no", "referenceNo"
                    )
                    prior_line_id = _field(item, "order_item_no", "global_item_no", "id")
                    if prior_order_no and prior_line_id:
                        prior_verified = self.session.execute(
                            text(
                                "select exists (select 1 from fact_walmart_sample_order_items "
                                "where source_account_ref=:account "
                                "and platform_order_no=:order_no "
                                "and (source_order_line_id=:line_id or "
                                "(source_order_line_id=:legacy_line and source_order_id=:order_id "
                                "and store_id=:store)) "
                                "and ((is_valid_sample=true and sample_rule_version in "
                                "(:historical_rule,:verified_rule)) "
                                "or sample_rule_version=:cancelled_rule))"
                            ),
                            {
                                "account": self.source_account_ref,
                                "order_no": prior_order_no,
                                "line_id": prior_line_id,
                                "legacy_line": _field(item, "global_item_no"),
                                "order_id": source_order_id,
                                "store": store_id,
                                "historical_rule": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                                "verified_rule": VERIFIED_SAMPLE_RULE_VERSION,
                                "cancelled_rule": CANCELLED_VERIFIED_SAMPLE_RULE_VERSION,
                            },
                        ).scalar_one()
                        if prior_verified:
                            if isolation is None:
                                raise DataPagesMartInvariantError(
                                    "DATA_PAGES_VERIFIED_SAMPLE_CHANGED",
                                    business_date=self.business_date,
                                )
                            prior_rows = (
                                self.session.execute(
                                    text(
                                        "select * from fact_walmart_sample_order_items "
                                        "where source_account_ref=:account "
                                        "and platform_order_no=:order_no "
                                        "and (source_order_line_id=:line_id or "
                                        "(source_order_line_id=:legacy_line and source_order_id=:order_id "
                                        "and store_id=:store)) "
                                        "and ((is_valid_sample=true and sample_rule_version in "
                                        "(:historical_rule,:verified_rule)) "
                                        "or sample_rule_version=:cancelled_rule) for update"
                                    ),
                                    {
                                        "account": self.source_account_ref,
                                        "order_no": prior_order_no,
                                        "line_id": prior_line_id,
                                        "legacy_line": _field(item, "global_item_no"),
                                        "order_id": source_order_id,
                                        "store": store_id,
                                        "historical_rule": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                                        "verified_rule": VERIFIED_SAMPLE_RULE_VERSION,
                                        "cancelled_rule": CANCELLED_VERIFIED_SAMPLE_RULE_VERSION,
                                    },
                                )
                                .mappings()
                                .all()
                            )
                            if not prior_rows:
                                raise DataPagesMartInvariantError(
                                    "DATA_PAGES_VERIFIED_SAMPLE_CHANGED",
                                    business_date=self.business_date,
                                )
                            for prior_row in prior_rows:
                                isolation.conflict(prior_row, None)
                            continue
                    if not full_discount:
                        continue
                    # Full item discount alone is NOT evidence that the order
                    # total is zero. Keep it as a candidate, never a verified
                    # sample, so the existing operator workflow can investigate.
                quantity = _decimal(item.get("quantity"))
                if quantity is None or quantity <= 0:
                    self.summary.sample_unresolved_rows += 1
                    continue
                unit_price = _decimal(item.get("unit_price_amount"))
                if unit_price is None:
                    if item_price is not None and quantity == Decimal("1"):
                        unit_price = item_price
                    else:
                        # Keep a nullable-price candidate; never infer a unit
                        # price from an unverified multi-unit row amount.
                        self.summary.sample_unresolved_rows += 1
                platform_order_no = _field(item, "platform_order_no") or _field(
                    row, "platform_order_no", "reference_no", "referenceNo"
                )
                source_order_line_id = _field(item, "order_item_no", "global_item_no", "id")
                if not platform_order_no or not source_order_line_id:
                    # Raw provider capture remains available for review.
                    # A single malformed candidate cannot block all stores.
                    self.summary.sample_unresolved_rows += 1
                    continue
                # YC00512_VERIFIED_LEGACY_LINE_ALIAS_V2
                # Historic verified facts used global_item_no; newer Order V2 facts
                # use order_item_no. Alias ONLY an already verified same-source line.
                old_line_id = _field(item, "global_item_no")
                new_line_id = _field(item, "order_item_no")
                legacy_verified = None
                if (
                    old_line_id
                    and new_line_id
                    and old_line_id != new_line_id
                    and source_order_id
                    and store_id
                    and platform_order_no
                ):
                    candidates = (
                        self.session.execute(
                            text(
                                "select business_date_utc_minus_7,source_order_id,platform_order_no,"
                                "store_id,platform_code,source_order_line_id,item_id,msku,local_sku,"
                                "quantity,unit_price_amount,unit_price_currency_code,order_total_amount,"
                                "order_total_currency_code,cancel_time_raw,is_cancelled,store_name "
                                "from fact_walmart_sample_order_items "
                                "where source_account_ref=:account and store_id=:store "
                                "and source_order_id=:order_id and platform_order_no=:platform_order "
                                "and business_date_utc_minus_7=:day "
                                "and source_order_line_id in (:legacy_line,:current_line) "
                                "and ((is_valid_sample=true and sample_rule_version in (:rule_v3,:rule_v5)) "
                                "or sample_rule_version=:cancelled_rule) for update"
                            ),
                            {
                                "account": self.source_account_ref,
                                "store": store_id,
                                "order_id": source_order_id,
                                "platform_order": platform_order_no,
                                "day": self.business_date,
                                "legacy_line": old_line_id,
                                "current_line": new_line_id,
                                "rule_v3": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                                "rule_v5": VERIFIED_SAMPLE_RULE_VERSION,
                                "cancelled_rule": CANCELLED_VERIFIED_SAMPLE_RULE_VERSION,
                            },
                        )
                        .mappings()
                        .all()
                    )
                    if len(candidates) > 1:
                        if isolation is None:
                            raise DataPagesMartInvariantError(
                                "DATA_PAGES_VERIFIED_LINE_ALIAS_AMBIGUOUS",
                                business_date=self.business_date,
                            )
                        for candidate in candidates:
                            isolation.conflict(
                                candidate, None, "DATA_PAGES_VERIFIED_LINE_ALIAS_AMBIGUOUS"
                            )
                        continue
                    if candidates:
                        existing_line = str(candidates[0]["source_order_line_id"])
                        if existing_line == old_line_id:
                            source_order_line_id = old_line_id
                            legacy_verified = dict(candidates[0])
                # Do not invent an item ID for new samples. For an existing
                # verified legacy line only, reuse its prior verified ID when
                # the provider omits item_id and the catalog cannot resolve it.
                # Source's verified zero-paid total is sufficient for sample identity;
                # item attribution remains an independent strict listing check.
                provider_item_id = _field(item, "item_id", "platform_product_id")
                resolved_item_id = (
                    self._hotfix_unique_sample_item_id(
                        store_id,
                        _field(item, "msku"),
                        _field(item, "local_sku", "sku"),
                    )
                    if order_total == Decimal("0")
                    else None
                )
                identity_agrees = resolved_item_id is not None and (
                    provider_item_id is None or provider_item_id == resolved_item_id
                )
                # Pre-resolve the item ID even if auto-approval is off, to allow
                # exact replay of already verified sample facts (YC00512).
                effective_item_id = resolved_item_id if identity_agrees else provider_item_id
                # Keep cancelled, price-mismatched, and ambiguous lines as candidates.
                if legacy_verified is not None:
                    # The writer's strict evidence comparison below still checks
                    # all other persisted fields and rejects any changed replay.
                    if order_total != Decimal("0"):
                        if isolation is not None:
                            isolation.conflict(legacy_verified, None)
                            continue
                        raise DataPagesMartInvariantError(
                            "DATA_PAGES_VERIFIED_SAMPLE_CHANGED",
                            business_date=self.business_date,
                        )
                    if not is_cancelled and effective_item_id is None and provider_item_id is None:
                        effective_item_id = legacy_verified["item_id"]
                values: dict[str, object] = {
                    "id": str(uuid4()),
                    "business_date_utc_minus_7": self.business_date,
                    "source_account_ref": self.source_account_ref,
                    "source_order_id": source_order_id,
                    "platform_order_no": platform_order_no,
                    "store_id": store_id,
                    "store_name": store_name,
                    "platform_code": platform_code,
                    "source_order_line_id": source_order_line_id,
                    "item_id": effective_item_id,
                    "msku": _field(item, "msku"),
                    "local_sku": _field(item, "local_sku", "sku"),
                    "quantity": quantity,
                    "unit_price_amount": unit_price,
                    "unit_price_currency_code": (
                        _field(item, "unit_price_currency_code", "currency") or currency_code
                    ),
                    "order_total_amount": order_total,
                    "order_total_currency_code": currency_code,
                    "cancel_time_raw": cancel_time_raw,
                    "is_cancelled": is_cancelled,
                    "is_valid_sample": False,
                    "sample_rule_version": SAMPLE_RULE_VERSION,
                    "historical_rule": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                    "verified_rule": VERIFIED_SAMPLE_RULE_VERSION,
                    "changed_rule": "provider-verified-changed-v5",
                    "cancelled_rule": CANCELLED_VERIFIED_SAMPLE_RULE_VERSION,
                    **_timestamps(),
                }
                self.session.execute(
                    text("select pg_advisory_xact_lock(hashtextextended(:identity,0))"),
                    {
                        "identity": repr(
                            (self.source_account_ref, platform_order_no, source_order_line_id)
                        )
                    },
                )
                verified = (
                    self.session.execute(
                        text(
                            "select business_date_utc_minus_7,source_order_id,platform_order_no,"
                            "store_id,platform_code,source_order_line_id,item_id,msku,local_sku,"
                            "quantity,unit_price_amount,unit_price_currency_code,order_total_amount,"
                            "order_total_currency_code,cancel_time_raw,is_cancelled,sample_rule_version,store_name "
                            "from fact_walmart_sample_order_items "
                            "where source_account_ref=:source_account_ref "
                            "and platform_order_no=:platform_order_no "
                            "and source_order_line_id=:source_order_line_id "
                            "and ((is_valid_sample=true and sample_rule_version in "
                            "(:historical_rule,:verified_rule)) "
                            "or sample_rule_version=:cancelled_rule) for update"
                        ),
                        values,
                    )
                    .mappings()
                    .first()
                )
                if verified is not None:
                    prior = dict(verified)
                    if _verified_sample_cancellation_only(prior, values, order_status_raw):
                        if isolation is not None:
                            isolation.observe(
                                prior,
                                values,
                                cancellation_changed=(
                                    prior.get("sample_rule_version")
                                    != CANCELLED_VERIFIED_SAMPLE_RULE_VERSION
                                ),
                            )
                        # Keep the verified identity and amounts intact; only revoke
                        # eligibility. Replays preserve the first cancellation evidence.
                        self.session.execute(
                            text(
                                "update fact_walmart_sample_order_items "
                                "set cancel_time_raw=case when sample_rule_version=:cancelled_rule "
                                "then cancel_time_raw else :cancel_time_raw end, "
                                "updated_at=case when sample_rule_version=:cancelled_rule "
                                "then updated_at else :updated_at end, "
                                "is_cancelled=true,is_valid_sample=false,"
                                "sample_rule_version=:cancelled_rule,synced_at=:synced_at "
                                "where source_account_ref=:source_account_ref "
                                "and platform_order_no=:platform_order_no "
                                "and source_order_line_id=:source_order_line_id"
                            ),
                            values,
                        )
                        count += 1
                        continue
                    if (
                        prior.get("sample_rule_version") == CANCELLED_VERIFIED_SAMPLE_RULE_VERSION
                        or _sample_evidence_missing(values)
                        or bool(values["is_cancelled"])
                        or _sample_evidence_changed(prior, values)
                    ):
                        if isolation is not None:
                            isolation.conflict(prior, values)
                            continue
                        raise DataPagesMartInvariantError(
                            "DATA_PAGES_VERIFIED_SAMPLE_CHANGED",
                            business_date=self.business_date,
                        )
                    if isolation is not None:
                        isolation.observe(prior, values)

                self.session.execute(
                    text(
                        "insert into fact_walmart_sample_order_items "
                        "(id,business_date_utc_minus_7,business_timezone,source_account_ref,"
                        "source_order_id,platform_order_no,store_id,store_name,platform_code,"
                        "source_order_line_id,item_id,msku,local_sku,quantity,unit_price_amount,"
                        "unit_price_currency_code,order_total_amount,order_total_currency_code,"
                        "cancel_time_raw,is_cancelled,is_valid_sample,sample_rule_version,"
                        "synced_at,created_at,updated_at) values "
                        "(:id,:business_date_utc_minus_7,'America/Los_Angeles',:source_account_ref,"
                        ":source_order_id,:platform_order_no,:store_id,:store_name,:platform_code,"
                        ":source_order_line_id,:item_id,:msku,:local_sku,:quantity,:unit_price_amount,"
                        ":unit_price_currency_code,:order_total_amount,:order_total_currency_code,"
                        ":cancel_time_raw,:is_cancelled,:is_valid_sample,:sample_rule_version,"
                        ":synced_at,:created_at,:updated_at) "
                        "on conflict (source_account_ref,platform_order_no,source_order_line_id) "
                        "do update set business_date_utc_minus_7=excluded.business_date_utc_minus_7,"
                        "store_id=excluded.store_id,store_name=excluded.store_name,"
                        "platform_code=excluded.platform_code,"
                        "item_id=case when "
                        "fact_walmart_sample_order_items.store_id is not distinct from excluded.store_id "
                        "and fact_walmart_sample_order_items.msku is not distinct from excluded.msku "
                        "then coalesce(excluded.item_id,fact_walmart_sample_order_items.item_id) "
                        "else excluded.item_id end,msku=excluded.msku,"
                        "local_sku=excluded.local_sku,quantity=excluded.quantity,"
                        "unit_price_amount=excluded.unit_price_amount,"
                        "unit_price_currency_code=excluded.unit_price_currency_code,"
                        "order_total_amount=excluded.order_total_amount,"
                        "order_total_currency_code=excluded.order_total_currency_code,"
                        "cancel_time_raw=excluded.cancel_time_raw,is_cancelled=excluded.is_cancelled,"
                        f"is_valid_sample=case when {verified_unchanged} then true else false end,"
                        f"sample_rule_version=case when {verified_unchanged} "
                        "then fact_walmart_sample_order_items.sample_rule_version when "
                        "fact_walmart_sample_order_items.is_valid_sample=true "
                        "and fact_walmart_sample_order_items.sample_rule_version in "
                        "(:historical_rule,:verified_rule) "
                        "then :changed_rule else excluded.sample_rule_version end,"
                        "synced_at=excluded.synced_at,updated_at=excluded.updated_at "
                        "where fact_walmart_sample_order_items.sample_rule_version <> 'owner-approved-raw-zero-full-discount-v1' "
                        "and fact_walmart_sample_order_items.sample_rule_version<>:cancelled_rule"
                    ),
                    values,
                )
                count += 1
        # Changed or missing previously verified lines must stop MART refresh.
        # Without platform verification evidence, do not silently reclassify as paid sales.
        changed = int(
            self.session.execute(
                text(
                    "select count(*) from fact_walmart_sample_order_items "
                    "where source_account_ref=:account and business_date_utc_minus_7=:day "
                    "and sample_rule_version=:changed_rule"
                ),
                {
                    "account": self.source_account_ref,
                    "day": self.business_date,
                    "changed_rule": "provider-verified-changed-v5",
                },
            ).scalar_one()
        )
        if changed:
            raise DataPagesMartInvariantError(
                "DATA_PAGES_VERIFIED_SAMPLE_CHANGED", business_date=self.business_date
            )
        unseen = int(
            self.session.execute(
                text(
                    "select count(*) from fact_walmart_sample_order_items "
                    "where source_account_ref=:account and business_date_utc_minus_7=:day "
                    "and is_valid_sample=true and sample_rule_version in "
                    "(:historical_rule,:verified_rule) "
                    "and synced_at < :started_at"
                ),
                {
                    "account": self.source_account_ref,
                    "day": self.business_date,
                    "historical_rule": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                    "verified_rule": VERIFIED_SAMPLE_RULE_VERSION,
                    "started_at": refresh_started_at,
                },
            ).scalar_one()
        )
        if unseen:
            if isolation is None:
                raise DataPagesMartInvariantError(
                    "DATA_PAGES_VERIFIED_SAMPLE_NOT_OBSERVED", business_date=self.business_date
                )
            missing_rows = (
                self.session.execute(
                    text(
                        "select * from fact_walmart_sample_order_items "
                        "where source_account_ref=:account and business_date_utc_minus_7=:day "
                        "and is_valid_sample=true and sample_rule_version in "
                        "(:historical_rule,:verified_rule) and synced_at<:started_at for update"
                    ),
                    {
                        "account": self.source_account_ref,
                        "day": self.business_date,
                        "historical_rule": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                        "verified_rule": VERIFIED_SAMPLE_RULE_VERSION,
                        "started_at": refresh_started_at,
                    },
                )
                .mappings()
                .all()
            )
            if len(missing_rows) != unseen:
                raise DataPagesMartInvariantError(
                    "DATA_PAGES_VERIFIED_SAMPLE_NOT_OBSERVED", business_date=self.business_date
                )
            for missing_row in missing_rows:
                isolation.missing(missing_row)
        if isolation is not None:
            isolation.finish()
        return count

    def _resolve_sample_items(self) -> int:
        """Enrich a sample only from one unique listing identity.

        SaleStat may not include zero-dollar orders, so its absence is not a
        veto; an actual contradictory SaleStat Item ID remains a hard veto.
        """

        self.session.execute(
            text(
                "with listing_candidates as ("
                "select s.id, min(l.item_id) as item_id, count(distinct l.item_id) as item_count "
                "from fact_walmart_sample_order_items s "
                "join dim_walmart_listings l "
                "on l.source_account_ref=s.source_account_ref "
                "and l.store_id=s.store_id and trim(l.msku)=trim(s.msku) "
                "where s.source_account_ref=:account "
                "and s.business_date_utc_minus_7=:day "
                "and s.item_id is null "
                "and s.store_id is not null and s.msku is not null and trim(s.msku)<>'' "
                "and l.item_id is not null "
                "and s.local_sku is not null and trim(s.local_sku)<>'' "
                "and trim(l.local_sku)=trim(s.local_sku) "
                "group by s.id"
                "), sales_candidates as ("
                "select s.id, min(f.item_id) as item_id, count(distinct f.item_id) as item_count "
                "from fact_walmart_sample_order_items s "
                "join fact_walmart_sales_item_daily f "
                "on f.source_account_ref=s.source_account_ref "
                "and f.business_date_la=s.business_date_utc_minus_7 "
                "and f.store_id=s.store_id and trim(f.msku)=trim(s.msku) "
                "and f.allocation_status='direct' "
                "where s.source_account_ref=:account "
                "and s.business_date_utc_minus_7=:day "
                "and s.item_id is null "
                "and s.store_id is not null and s.msku is not null and trim(s.msku)<>'' "
                "and f.item_id is not null "
                "group by s.id"
                "), resolved as ("
                "select l.id, l.item_id "
                "from listing_candidates l "
                "left join sales_candidates f on f.id=l.id "
                "where l.item_count=1 and (f.id is null or "
                "(f.item_count=1 and l.item_id=f.item_id))"
                ") "
                "update fact_walmart_sample_order_items s "
                "set item_id=r.item_id, updated_at=now() "
                "from resolved r where s.id=r.id and s.item_id is null"
            ),
            {"account": self.source_account_ref, "day": self.business_date},
        )

        # SZZSBJ_ZERO_PAID_AUTO_V1
        # Use the source sample-order evidence as the authoritative zero-paid
        # identity; order V2 FACT may have different line IDs or date windows.
        # A sample may be real even if SaleStat omits it or reports another day.
        # Finance MART still blocks over-deduction and disputed profit.
        self.session.execute(
            text(
                "update fact_walmart_sample_order_items s "
                "set is_valid_sample=true, "
                "sample_rule_version=:verified, updated_at=now() "
                "where s.source_account_ref=:account "
                "and s.business_date_utc_minus_7=:day "
                "and s.is_valid_sample=false "
                "and s.is_cancelled=false "
                "and s.order_total_amount=0 "
                "and s.quantity>0 "
                "and s.unit_price_amount is not null "
                "and s.store_id is not null "
                "and s.item_id is not null "
                "and s.msku is not null and trim(s.msku)<>'' "
                "and s.local_sku is not null and trim(s.local_sku)<>'' "
                "and exists ("
                "select 1 from dim_walmart_listings l "
                "where l.source_account_ref=s.source_account_ref "
                "and l.store_id=s.store_id "
                "and l.item_id=s.item_id "
                "and trim(l.msku)=trim(s.msku)) "
                "and s.source_order_id is not null "
                "and s.platform_order_no is not null "
                "and s.source_order_line_id is not null "
                f"and not {active_sample_scope_sql('s', 'business_date_utc_minus_7')}"
            ),
            {
                "account": self.source_account_ref,
                "day": self.business_date,
                "verified": VERIFIED_SAMPLE_RULE_VERSION,
            },
        )

        unresolved_candidates = int(
            self.session.execute(
                text(
                    "select count(*) from fact_walmart_sample_order_items s "
                    "where s.source_account_ref=:account and s.business_date_utc_minus_7=:day "
                    "and ("
                    "s.store_id is null or s.item_id is null or s.msku is null or trim(s.msku)='' or "
                    "not exists (select 1 from dim_walmart_listings l "
                    "where l.source_account_ref=s.source_account_ref "
                    "and l.store_id=s.store_id and l.item_id=s.item_id "
                    "and trim(l.msku)=trim(s.msku)) or "
                    "not exists (select 1 from fact_walmart_sales_item_daily f "
                    "where f.source_account_ref=s.source_account_ref "
                    "and f.business_date_la=s.business_date_utc_minus_7 "
                    "and f.store_id=s.store_id and f.item_id=s.item_id "
                    "and trim(f.msku)=trim(s.msku) and f.allocation_status='direct')"
                    ")"
                ),
                {"account": self.source_account_ref, "day": self.business_date},
            ).scalar_one()
        )
        # Unverified candidates remain outside financial totals, but approved
        # sample rows lacking identity, cost basis, or matching sales must block.
        invalid_verified = int(
            self.session.execute(
                text(
                    "select count(*) from fact_walmart_sample_order_items s "
                    "where s.source_account_ref=:account and s.business_date_utc_minus_7=:day "
                    "and s.is_valid_sample=true and s.sample_rule_version in "
                    "(:historical_rule,:verified_rule,'owner-approved-raw-zero-full-discount-v1') "
                    "and (s.is_cancelled=true or s.quantity is null or s.quantity<=0 "
                    "or s.unit_price_amount is null "
                    "or s.store_id is null or s.item_id is null "
                    "or s.msku is null or trim(s.msku)='' "
                    "or not exists (select 1 from dim_walmart_listings l "
                    "where l.source_account_ref=s.source_account_ref "
                    "and l.store_id=s.store_id and l.item_id=s.item_id "
                    "and trim(l.msku)=trim(s.msku)) "
                    ")"
                ),
                {
                    "account": self.source_account_ref,
                    "day": self.business_date,
                    "historical_rule": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                    "verified_rule": VERIFIED_SAMPLE_RULE_VERSION,
                },
            ).scalar_one()
        )
        if invalid_verified:
            raise DataPagesMartInvariantError(
                "DATA_PAGES_VERIFIED_SAMPLE_IDENTITY_UNRESOLVED",
                business_date=self.business_date,
            )
        return unresolved_candidates

    def _refund_business_date(
        self,
        refund: Mapping[str, Any],
        order: Mapping[str, Any] | None,
    ) -> date | None:
        """Return the original sales day used for refund attribution."""

        if order is not None and order.get("business_date_la") is not None:
            return order["business_date_la"]
        return None

    def _reprice_refunds(self) -> int:
        """Persist completed provider refund amount against the original sales day."""

        refunds = (
            self.session.execute(
                text(
                    "select id,source_return_order_id,store_id,item_id,msku,local_sku,"
                    "customer_order_id,purchase_order_id,refund_status_raw,quantity,"
                    "refund_amount,refund_currency_code from fact_walmart_refund_items "
                    "where source_account_ref=:account and business_date_la=:day "
                    "and refund_status_raw='REFUND_COMPLETED'"
                ),
                {"account": self.source_account_ref, "day": self.business_date},
            )
            .mappings()
            .all()
        )
        unresolved = 0
        now = _now()
        for refund in refunds:
            quantity = _decimal(refund["quantity"])
            provider_refund = _decimal(refund["refund_amount"])
            order = self._match_refund_order_line(refund)
            business_date = self._refund_business_date(refund, order)
            status = "calculated"
            if quantity is None or quantity <= 0:
                status = "quantity_missing"
            elif provider_refund is None or provider_refund < 0:
                status = "unit_price_missing"
            elif order is None or business_date is None:
                status = "order_not_matched"

            if status != "calculated":
                unresolved += 1

            persisted_business_date = business_date or self.business_date
            self.session.execute(
                text(
                    "insert into dws_walmart_refund_business_amounts "
                    "(id,refund_fact_id,source_account_ref,business_date_la,store_id,item_id,"
                    "local_sku,source_order_item_id,quantity,unit_sales_amount,gross_refund_sales_amount,"
                    "commission_rate,commission_amount,net_refund_amount,currency_code,"
                    "provider_refund_amount,provider_refund_currency_code,calculation_status,"
                    "rule_version,calculated_at,created_at,updated_at) values "
                    "(:id,:refund_fact_id,:source_account_ref,:business_date_la,:store_id,:item_id,"
                    ":local_sku,:source_order_item_id,:quantity,:unit_sales_amount,"
                    ":gross_refund_sales_amount,:commission_rate,:commission_amount,"
                    ":net_refund_amount,:currency_code,:provider_refund_amount,"
                    ":provider_refund_currency_code,:calculation_status,:rule_version,"
                    ":calculated_at,:created_at,:updated_at) on conflict (refund_fact_id) do update set "
                    "business_date_la=excluded.business_date_la,store_id=excluded.store_id,"
                    "item_id=excluded.item_id,local_sku=excluded.local_sku,"
                    "source_order_item_id=excluded.source_order_item_id,quantity=excluded.quantity,"
                    "unit_sales_amount=excluded.unit_sales_amount,"
                    "gross_refund_sales_amount=excluded.gross_refund_sales_amount,"
                    "commission_rate=excluded.commission_rate,commission_amount=excluded.commission_amount,"
                    "net_refund_amount=excluded.net_refund_amount,currency_code=excluded.currency_code,"
                    "provider_refund_amount=excluded.provider_refund_amount,"
                    "provider_refund_currency_code=excluded.provider_refund_currency_code,"
                    "calculation_status=excluded.calculation_status,rule_version=excluded.rule_version,"
                    "calculated_at=excluded.calculated_at,updated_at=excluded.updated_at"
                ),
                {
                    "id": str(uuid4()),
                    "refund_fact_id": str(refund["id"]),
                    "source_account_ref": self.source_account_ref,
                    "business_date_la": persisted_business_date,
                    "store_id": refund.get("store_id"),
                    "item_id": refund.get("item_id"),
                    "local_sku": refund.get("local_sku"),
                    "source_order_item_id": str(order["id"]) if order is not None else None,
                    "quantity": quantity,
                    "unit_sales_amount": None,
                    "gross_refund_sales_amount": provider_refund
                    if status == "calculated"
                    else None,
                    "commission_rate": Decimal("0"),
                    "commission_amount": Decimal("0") if status == "calculated" else None,
                    "net_refund_amount": provider_refund if status == "calculated" else None,
                    "currency_code": refund.get("refund_currency_code") or "USD",
                    "provider_refund_amount": provider_refund,
                    "provider_refund_currency_code": refund.get("refund_currency_code"),
                    "calculation_status": status,
                    "rule_version": REFUND_RULE_VERSION,
                    "calculated_at": now,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        return unresolved

    def _match_refund_order_line(self, refund: Mapping[str, Any]) -> Mapping[str, Any] | None:
        customer_order_id = _text_or_none(refund.get("customer_order_id"))
        purchase_order_id = _text_or_none(refund.get("purchase_order_id"))
        if not customer_order_id and not purchase_order_id:
            return None
        return (
            self.session.execute(
                text(
                    "select id,source_order_id,store_id,item_id,msku,local_sku,quantity,"
                    "sales_revenue_amount,sales_revenue_currency_code,business_date_la "
                    "from fact_walmart_order_items where source_account_ref=:account "
                    "and ((cast(:customer_order_id as text) is not null "
                    "and source_order_id=cast(:customer_order_id as text)) "
                    "or (cast(:purchase_order_id as text) is not null "
                    "and source_order_id=cast(:purchase_order_id as text))) "
                    "and (cast(:store_id as text) is null or store_id=cast(:store_id as text)) and ("
                    "(cast(:item_id as text) is not null and item_id=cast(:item_id as text)) or "
                    "(cast(:local_sku as text) is not null "
                    "and trim(local_sku)=trim(cast(:local_sku as text))) or "
                    "(cast(:msku as text) is not null and trim(msku)=trim(cast(:msku as text)))) "
                    "order by case "
                    "when cast(:item_id as text) is not null and item_id=cast(:item_id as text) then 0 "
                    "when cast(:local_sku as text) is not null "
                    "and trim(local_sku)=trim(cast(:local_sku as text)) then 1 else 2 end,"
                    "business_date_la desc nulls last,updated_at desc limit 1"
                ),
                {
                    "account": self.source_account_ref,
                    "customer_order_id": customer_order_id,
                    "purchase_order_id": purchase_order_id,
                    "store_id": refund.get("store_id"),
                    "item_id": refund.get("item_id"),
                    "local_sku": refund.get("local_sku"),
                    "msku": refund.get("msku"),
                },
            )
            .mappings()
            .first()
        )

    def _store_commission_rate(self, store_id: object) -> Decimal:
        if store_id is None:
            return DEFAULT_STORE_COMMISSION_RATE
        value = self.session.execute(
            text(
                "select commission_rate from ref_store_commission_rule_versions "
                "where source_account_ref=:account and platform_code='walmart' "
                "and store_id=:store_id and is_active=true and effective_from<=:day "
                "and (effective_to is null or effective_to>:day) "
                "order by effective_from desc limit 1"
            ),
            {
                "account": self.source_account_ref,
                "store_id": str(store_id),
                "day": self.business_date,
            },
        ).scalar_one_or_none()
        return _decimal(value) or DEFAULT_STORE_COMMISSION_RATE

    def _refresh_daily_sales_mart(self) -> int:
        from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

        lock_sem_mart(self.session, self.source_account_ref, self.business_date)
        from app.modules.integration_sync.wfs_rebuild_guard import booked

        if booked(self.session, self.source_account_ref, self.business_date):
            raise ValueError("WFS_RATE_REQUIRES_V4")
        # These retired writers cannot reproduce sale-day rate history.
        from app.modules.warehouse_wfs.operating_rates import active_rates

        if active_rates(self.session, self.source_account_ref, self.business_date):
            raise ValueError("WFS_RATE_REQUIRES_V4")
        now = _now()
        return_status = (
            "provider_permission_403" if self.summary.return_permission_403 else "loaded"
        )
        self.session.execute(
            text(
                "delete from mart_daily_sales_item_day where source_account_ref=:account "
                "and business_date_la=:day"
            ),
            {"account": self.source_account_ref, "day": self.business_date},
        )
        self.session.execute(
            text(
                "with s as (select business_date_la,source_account_ref,store_id,item_id,"
                "coalesce(msku,'') msku,local_sku,product_name,coalesce(sales_qty,0) sales_qty,"
                "coalesce(order_count,0) order_count,coalesce(sales_amount,0) sales_amount,"
                "coalesce(sales_currency_code,'USD') currency_code from fact_walmart_sales_item_daily "
                "where source_account_ref=:account and business_date_la=:day and allocation_status='direct'),"
                "sample as (select source_account_ref,business_date_utc_minus_7 business_date_la,store_id,item_id,"
                "sum(coalesce(unit_price_amount,0)*coalesce(quantity,0)) sample_amount "
                "from fact_walmart_sample_order_items where source_account_ref=:account "
                "and business_date_utc_minus_7=:day and is_valid_sample=true and item_id is not null "
                "group by 1,2,3,4),"
                "r as (select f.source_account_ref,f.business_date_la,f.store_id,f.item_id,"
                "sum(coalesce(f.quantity,0)) return_qty,"
                "sum(coalesce(b.net_refund_amount,0)) filter (where b.calculation_status='calculated') refund_amount,"
                "coalesce(max(b.currency_code) filter (where b.calculation_status='calculated'),"
                "max(f.refund_currency_code),'USD') refund_currency_code,"
                "count(*) filter (where b.calculation_status is distinct from 'calculated') refund_unpriced_count "
                "from fact_walmart_refund_items f left join dws_walmart_refund_business_amounts b "
                "on b.refund_fact_id=f.id where f.source_account_ref=:account and f.business_date_la=:day "
                "and f.store_id is not null and f.item_id is not null group by 1,2,3,4),"
                "a as (select source_account_ref,business_date_la,store_id,item_id,msku,"
                "sum(coalesce(ad_spend_amount,0)) ad_spend from fact_walmart_ad_item_sp_daily "
                "where source_account_ref=:account and business_date_la=:day and store_id is not null "
                "and item_id is not null and msku is not null and trim(msku)<>'' group by 1,2,3,4,5),"
                "sem_raw as (select task_id,created_at,nullif(row_json ->> 'Date','')::date sem_date,"
                "store_id,nullif(row_json ->> 'Campaign ID','') campaign_id,row_json ->> 'Campaign Name' campaign_name,"
                "(regexp_match(row_json ->> 'Campaign Name','(^|[^0-9])([0-9]{11})([^0-9]|$)'))[2] parsed_item_id,"
                "coalesce(nullif(regexp_replace(coalesce(row_json ->> 'Spend',''),'[^0-9.-]','','g'),'')::numeric,0) spend "
                "from legacy_mirror.raw_walmart_sem_csv where csv_type='sem_daily' "
                "and nullif(row_json ->> 'Date','')::date=:day),"
                "sem_latest_task as (select distinct on (store_id,sem_date) store_id,sem_date,task_id "
                "from (select distinct store_id,sem_date,task_id,created_at from sem_raw) t "
                "order by store_id,sem_date,created_at desc,task_id desc),"
                "sem_latest as (select r.* from sem_raw r join sem_latest_task l "
                "on l.store_id=r.store_id and l.sem_date=r.sem_date and l.task_id=r.task_id),"
                "sem_campaign_map as (select store_id,campaign_id,min(parsed_item_id) mapped_item_id "
                "from (select store_id,nullif(row_json ->> 'Campaign ID','') campaign_id,"
                "(regexp_match(row_json ->> 'Campaign Name','(^|[^0-9])([0-9]{11})([^0-9]|$)'))[2] parsed_item_id "
                "from legacy_mirror.raw_walmart_sem_csv where csv_type='sem_daily') h "
                "where campaign_id is not null and parsed_item_id is not null "
                "group by store_id,campaign_id having count(distinct parsed_item_id)=1),"
                "sem as (select s.sem_date,s.store_id,coalesce(s.parsed_item_id,m.mapped_item_id) item_id,"
                "sum(s.spend) sem_ad_spend from sem_latest s left join sem_campaign_map m "
                "on m.store_id=s.store_id and m.campaign_id=s.campaign_id "
                "where coalesce(s.parsed_item_id,m.mapped_item_id) is not null "
                "group by s.sem_date,s.store_id,coalesce(s.parsed_item_id,m.mapped_item_id)),"
                "commission as (select distinct on (store_id) store_id,id rule_id,commission_rate,rule_version "
                "from ref_store_commission_rule_versions where source_account_ref=:account "
                "and platform_code='walmart' and is_active=true and effective_from<=:day "
                "and (effective_to is null or effective_to>:day) "
                "order by store_id,effective_from desc,created_at desc),"
                "sku as (select distinct on (i.source_account_ref,"
                "lower(trim(coalesce(nullif(trim(p.sku),''),nullif(trim(i.lingxing_sku_code),''))))) "
                "i.source_account_ref,"
                "lower(trim(coalesce(nullif(trim(p.sku),''),nullif(trim(i.lingxing_sku_code),'')))) sku_key,"
                "coalesce(nullif(trim(c.owner_name),''),nullif(trim(c.owner_uid),'')) owner_ref,"
                "case when c.purchase_cost_currency_code='CNY' "
                "then c.purchase_cost_cny end purchase_cost_cny,"
                "pm.wfs_fulfillment_fee_usd wfs_fee_usd,"
                "case when c.us_first_leg_currency='CNY' then c.us_first_leg_cost "
                "when c.us_first_leg_currency='USD' and c.us_first_leg_cost=0 then 0 "
                "when c.us_first_leg_currency='USD' and pr.usd_cny_rate>0 "
                "then round(c.us_first_leg_cost*pr.usd_cny_rate,4) end first_leg_cny,"
                "pr.usd_cny_rate,pr.fx_date,pr.fx_source from dwd_lingxing_sku_identity_index i "
                "left join products p on p.id=i.product_id and p.deleted_at is null "
                "left join dwd_lingxing_sku_product_info_current c on c.identity_id=i.id "
                "left join dws_sku_base_profile_current b on b.identity_id=i.id "
                "left join dws_product_management_pricing_current pm on pm.identity_id=i.id "
                "left join ref_product_pricing_rule_versions pr on pr.id=pm.rule_version_id "
                "where i.source_account_ref=:account and i.is_active=true "
                "and coalesce(nullif(trim(p.sku),''),nullif(trim(i.lingxing_sku_code),'')) is not null "
                "order by i.source_account_ref,"
                "lower(trim(coalesce(nullif(trim(p.sku),''),nullif(trim(i.lingxing_sku_code),'')))),"
                "case when i.mapping_status='confirmed' then 0 else 1 end,"
                "c.source_observed_at desc nulls last,i.updated_at desc),"
                "base as (select s.*,l.store_name,coalesce(nullif(trim(l.msku),''),nullif(trim(s.msku),'')) listing_msku,"
                "coalesce(nullif(trim(l.local_sku),''),nullif(trim(s.local_sku),''),s.item_id) effective_sku,"
                "l.local_name,l.title,l.picture_url,l.platform_code,inv.wfs_available_quantity,"
                "coalesce(sample.sample_amount,0) sample_amount,r.return_qty,r.refund_amount,r.refund_currency_code,"
                "coalesce(r.refund_unpriced_count,0) refund_unpriced_count,coalesce(a.ad_spend,0) ad_spend,"
                "coalesce(sem.sem_ad_spend,0) sem_ad_spend,"
                "sku.owner_ref,sku.purchase_cost_cny,sku.wfs_fee_usd,sku.first_leg_cny,sku.usd_cny_rate,"
                "sku.fx_date,sku.fx_source,coalesce(commission.commission_rate,:default_commission_rate) commission_rate,"
                "commission.rule_id commission_rule_id from s left join dim_walmart_listings l "
                "on l.source_account_ref=s.source_account_ref and l.store_id=s.store_id and l.item_id=s.item_id "
                "left join fact_walmart_listing_inventory_daily inv on "
                "inv.source_account_ref=s.source_account_ref and inv.snapshot_date_la=s.business_date_la "
                "and inv.store_id=s.store_id and inv.item_id=s.item_id "
                "left join sample on sample.source_account_ref=s.source_account_ref "
                "and sample.business_date_la=s.business_date_la and sample.store_id=s.store_id "
                "and sample.item_id=s.item_id left join r on r.source_account_ref=s.source_account_ref "
                "and r.business_date_la=s.business_date_la and r.store_id=s.store_id and r.item_id=s.item_id "
                "left join a on a.source_account_ref=s.source_account_ref and a.business_date_la=s.business_date_la "
                "and a.store_id=s.store_id and a.item_id=s.item_id and a.msku=coalesce(nullif(trim(l.msku),''),"
                "nullif(trim(s.msku),'')) left join sem on sem.sem_date=s.business_date_la "
                "and sem.store_id=s.store_id and sem.item_id=s.item_id "
                "left join sku on sku.source_account_ref=s.source_account_ref "
                "and sku.sku_key=lower(trim(coalesce(nullif(trim(l.local_sku),''),nullif(trim(s.local_sku),''),s.item_id))) "
                "left join commission on commission.store_id=s.store_id) "
                "insert into mart_daily_sales_item_day "
                "(id,business_date_la,source_account_ref,platform_code,store_id,store_name,item_id,msku,local_sku,"
                "local_name,title,picture_url,owner_ref,sales_qty,order_count,sales_amount,sales_currency_code,"
                "sample_amount,sales_amount_excluding_sample,return_qty,refund_amount,refund_currency_code,"
                "ad_spend_amount,sem_ad_spend_amount,ad_spend_currency_code,ad_ratio,wfs_available_quantity,wfs_fee_unit_amount,"
                "wfs_fee_total_amount,wfs_fee_currency_code,purchase_cost_unit_cny,purchase_cost_total_usd,"
                "first_leg_cost_unit_cny,first_leg_cost_total_usd,exchange_rate,fx_date,fx_source,commission_rate,"
                "commission_rule_version_id,commission_fee_amount,commission_fee_currency_code,cost_status,"
                "missing_cost_codes_json,sales_7d_trend_json,source_lineage_json,calc_version,calculated_at,"
                "created_at,updated_at) select gen_random_uuid(),base.business_date_la,base.source_account_ref,"
                "coalesce(base.platform_code,'walmart'),base.store_id,base.store_name,base.item_id,base.listing_msku,"
                "base.effective_sku,base.local_name,base.title,base.picture_url,base.owner_ref,base.sales_qty,"
                "base.order_count,base.sales_amount,base.currency_code,base.sample_amount,base.sales_amount,"
                "base.return_qty,base.refund_amount,base.refund_currency_code,base.ad_spend,base.sem_ad_spend,'USD',"
                "case when base.sales_amount>0 then base.ad_spend/base.sales_amount else null end,"
                "base.wfs_available_quantity,base.wfs_fee_usd,base.wfs_fee_usd*base.sales_qty,'USD',"
                "base.purchase_cost_cny,case when base.purchase_cost_cny is not null and base.usd_cny_rate>0 "
                "then base.purchase_cost_cny*base.sales_qty/base.usd_cny_rate end,base.first_leg_cny,"
                "case when base.first_leg_cny is not null and base.usd_cny_rate>0 "
                "then base.first_leg_cny*base.sales_qty/base.usd_cny_rate end,base.usd_cny_rate,base.fx_date,"
                "base.fx_source,base.commission_rate,base.commission_rule_id,base.sales_amount*base.commission_rate,"
                "base.currency_code,case when base.purchase_cost_cny is not null and base.wfs_fee_usd is not null "
                "and base.first_leg_cny is not null and base.usd_cny_rate>0 and base.refund_unpriced_count=0 "
                "then 'complete' when base.purchase_cost_cny is not null or base.wfs_fee_usd is not null "
                "or base.first_leg_cny is not null or base.refund_unpriced_count>0 then 'partial' else 'missing' end,"
                "to_jsonb(array_remove(array["
                "case when base.purchase_cost_cny is null then 'purchase_cost_missing' end,"
                "case when base.wfs_fee_usd is null then 'wfs_fee_missing' end,"
                "case when base.first_leg_cny is null then 'first_leg_cost_missing' end,"
                "case when (base.purchase_cost_cny is not null or base.first_leg_cny is not null) "
                "and (base.usd_cny_rate is null or base.usd_cny_rate<=0) then 'fx_rate_missing' end,"
                "case when base.refund_unpriced_count>0 then 'refund_business_amount_missing' end]::text[],null)),"
                "'[]'::jsonb,jsonb_build_object('runner',cast(:runner as text),'basis','fact_walmart_sales_item_daily',"
                "'sku_cost_match','daily_sales.local_sku=product_management.sku','sample_basis',"
                "'fact_walmart_sample_order_items','refund_basis','dws_walmart_refund_business_amounts',"
                "'return_status',cast(:return_status as text)),cast(:runner as text),:now,:now,:now from base"
            ),
            {
                "account": self.source_account_ref,
                "day": self.business_date,
                "runner": BUSINESS_RULE_RUNNER_VERSION,
                "return_status": return_status,
                "default_commission_rate": DEFAULT_STORE_COMMISSION_RATE,
                "now": now,
            },
        )
        return _row_count(
            self.session,
            "mart_daily_sales_item_day",
            self.source_account_ref,
            self.business_date,
        )

    def _refresh_order_profit_mart(self) -> int:
        from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

        lock_sem_mart(self.session, self.source_account_ref, self.business_date)
        from app.modules.integration_sync.wfs_rebuild_guard import booked

        if booked(self.session, self.source_account_ref, self.business_date):
            raise ValueError("WFS_RATE_REQUIRES_V4")
        now = _now()
        self.session.execute(
            text(
                "delete from mart_order_profit_sku_day where source_account_ref=:account "
                "and business_date_la=:day"
            ),
            {"account": self.source_account_ref, "day": self.business_date},
        )
        self.session.execute(
            text(
                "insert into mart_order_profit_sku_day "
                "(id,business_date_la,source_account_ref,local_sku,item_ids_json,store_ids_json,store_count,item_count,"
                "sales_qty,order_count,sales_amount,sales_currency_code,refund_amount,ad_spend_amount,"
                "commission_fee_amount,wfs_fee_total_amount,purchase_cost_total_usd,first_leg_cost_total_usd,"
                "storage_fee_total_amount,gross_profit_amount,gross_profit_currency_code,cost_status,"
                "missing_cost_codes_json,source_lineage_json,calc_version,calculated_at,created_at,updated_at) "
                "select gen_random_uuid(),business_date_la,source_account_ref,coalesce(nullif(local_sku,''),item_id),"
                "jsonb_agg(distinct item_id),jsonb_agg(distinct store_id),count(distinct store_id),count(distinct item_id),"
                "sum(coalesce(sales_qty,0)),sum(coalesce(order_count,0)),sum(coalesce(sales_amount,0)),"
                "coalesce(max(sales_currency_code),'USD'),sum(coalesce(refund_amount,0)),sum(coalesce(ad_spend_amount,0)),"
                "sum(coalesce(commission_fee_amount,0)),sum(coalesce(wfs_fee_total_amount,0)),"
                "sum(coalesce(purchase_cost_total_usd,0)),sum(coalesce(first_leg_cost_total_usd,0)),"
                "sum(coalesce(storage_fee_total_amount,0)),null,'USD',"
                "case when bool_and(cost_status='complete') then 'complete' "
                "when bool_or(cost_status<>'missing') then 'partial' else 'missing' end,"
                "case when bool_and(cost_status='complete') then '[]'::jsonb "
                "else '[\"daily_sales_cost_incomplete\"]'::jsonb end,"
                "jsonb_build_object('runner',cast(:runner as text),'basis','mart_daily_sales_item_day'),"
                "cast(:runner as text),:now,:now,:now from mart_daily_sales_item_day "
                "where source_account_ref=:account and business_date_la=:day "
                "group by business_date_la,source_account_ref,coalesce(nullif(local_sku,''),item_id)"
            ),
            {
                "account": self.source_account_ref,
                "day": self.business_date,
                "runner": BUSINESS_RULE_RUNNER_VERSION,
                "now": now,
            },
        )
        return _row_count(
            self.session,
            "mart_order_profit_sku_day",
            self.source_account_ref,
            self.business_date,
        )


def _nested_text(row: dict[str, Any], list_key: str, field_name: str) -> str | None:
    value = _nested_first(row, list_key, field_name)
    return _text_or_none(value)


def _text_or_none(value: object) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def _order_unit_sales_amount(order: Mapping[str, Any] | None) -> Decimal | None:
    if order is None:
        return None
    total = _decimal(order.get("sales_revenue_amount"))
    quantity = _decimal(order.get("quantity"))
    if total is None or quantity is None or quantity <= 0:
        return None
    return total / quantity


def main() -> None:
    args = parse_args()
    if os.environ.get(AUTHORIZED_ENV) != "true":
        raise DataPagesRealSyncError("DATA_PAGES_REAL_SYNC_NOT_AUTHORIZED")
    settings = get_settings()
    if settings.app_env is not AppEnvironment.PRODUCTION:
        raise DataPagesRealSyncError("DATA_PAGES_REAL_SYNC_REQUIRES_PRODUCTION_ENV")
    if not settings.lingxing_enable_real_calls:
        raise DataPagesRealSyncError("DATA_PAGES_REAL_SYNC_REAL_CALLS_DISABLED")
    business_date = date.fromisoformat(args.business_date)
    source_account_ref = _safe_scope(args.source_account_ref)
    if not 1 <= args.page_size <= 200:
        raise DataPagesRealSyncError("DATA_PAGES_REAL_SYNC_PAGE_SIZE_INVALID")

    session_factory = get_session_factory()
    with session_factory() as session:
        IntegrationCatalogService(session).bootstrap_data_pages_governance(source_account_ref)
        with data_pages_client() as client:
            summary = DataPagesRealSyncRunner(
                session=session,
                client=client,
                source_account_ref=source_account_ref,
                business_date=business_date,
                page_size=args.page_size,
                campaign_type=args.campaign_type,
                max_advertisers=args.max_advertisers,
            ).execute()
    for line in summary.safe_lines():
        print(line)
