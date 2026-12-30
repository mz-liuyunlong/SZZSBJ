from __future__ import annotations

from app.modules.base_data_linkage import release_policy
from app.modules.warehouse_wfs import order_surcharge as lp
from app.modules.warehouse_wfs.operating_rates import (
    active_rates,
    confirmed_nonstandard,
    protected_cost,
)
from app.modules.base_data_linkage.release_policy import ACTUAL_WFS_SALES_DATE_RELEASED

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping
from uuid import uuid4

from sqlalchemy import text


from app.modules.integration_sync.data_pages_business_rules import (
    BUSINESS_RULE_RUNNER_VERSION,
    HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
    VERIFIED_SAMPLE_RULE_VERSION,
    DataPagesRealSyncRunner as BusinessRulesRunner,
)
from app.modules.integration_sync.data_pages_real_sync import (
    DataPagesRealSyncError,
    _order_purchase_date_la,
    _decimal,
    _field,
    _nested_first,
    _now,
    _row_count,
    _stable_hash,
    _timestamps,
)
from app.modules.integration_sync.data_pages_mart_invariants import DataPagesMartInvariantError
from app.modules.integration_sync.data_pages_finance_partial_isolation import (
    reserve_unallocated_sem_lines,
    record_sample_dispute,
    reset_sample_dispute_current,
)
from app.modules.integration_sync.data_pages_sem_source import (
    assert_sem_bookings,
    assert_sem_profit_rollup,
    load_sem_day_source,
    persist_sem_reserves,
    sem_mart_insert_statement,
)
from app.modules.integration_sync.data_pages_sample_isolation import (
    SAMPLE_CONFLICT_WARNING,
    mark_isolated_sample_finance,
)
from app.modules.product_management.daily_sales_costs import (
    DailySalesCostResolution,
    load_daily_sales_costs,
    normalize_sku_key,
)

from app.modules.business_rules.constants import DEFAULT_STORE_COMMISSION_RATE

from app.modules.warehouse_wfs.actual_sales_cost_reader import (
    compose_wfs_cost,
    load_actual_sales_costs,
)

DAILY_SALES_V2_VERSION = f"{BUSINESS_RULE_RUNNER_VERSION}+refund-v3-lpds+sampleguard-v5+c1"

ORDER_SNAPSHOT_FIELDS = (
    "platform_order_no",
    "reference_no",
    "provider_item_id",
    "msku",
    "local_sku",
    "quantity",
    "source_purchase_at_raw",
    "business_date_la",
    "order_status_raw",
    "order_sub_status_raw",
    "flow_node_raw",
    "lingxing_unit_price_usd",
    "sales_revenue_amount",
    "sales_revenue_currency_code",
    "order_total_amount",
    "order_total_currency_code",
    "discount_amount",
    "discount_currency_code",
)

LISTING_ITEM_ID_RESOLUTION_SOURCES = frozenset(
    {"listing_local_sku_unique", "listing_local_sku_msku_unique"}
)


def _order_identity_hash(
    source_account_ref: str,
    store_id: str,
    source_order_id: str,
    source_order_line_id: str,
) -> str:
    """Hash the immutable provider scope; mutable order values never affect identity."""

    return _stable_hash(
        {
            "source_account_ref": source_account_ref,
            "store_id": store_id,
            "source_order_id": source_order_id,
            "source_order_line_id": source_order_line_id,
        }
    )


def _snapshot_value(value: object) -> object:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _order_snapshot(values: Mapping[str, Any]) -> dict[str, object]:
    return {field: _snapshot_value(values.get(field)) for field in ORDER_SNAPSHOT_FIELDS}


def _changed_order_fields(prior: Mapping[str, Any], observed: Mapping[str, Any]) -> list[str]:
    prior_snapshot = _order_snapshot(prior)
    observed_snapshot = _order_snapshot(observed)
    return [
        field
        for field in ORDER_SNAPSHOT_FIELDS
        if prior_snapshot[field] != observed_snapshot[field]
    ]


def _money_decimal(value: object) -> Decimal | None:
    """Parse provider money strings while keeping the original numeric semantics."""
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    cleaned = str(value).strip().replace(",", "")
    for token in ("$", "¥", "￥", "USD", "CNY"):
        cleaned = cleaned.replace(token, "")
    cleaned = cleaned.strip()
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _cost_totals(
    cost: DailySalesCostResolution,
    quantity: Decimal,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
    fx = cost.exchange_rate
    purchase = (
        cost.purchase_cost_unit_cny * quantity / fx
        if cost.purchase_cost_unit_cny is not None and fx is not None and fx > 0
        else None
    )
    first_leg = (
        cost.first_leg_cost_unit_cny * quantity / fx
        if cost.first_leg_cost_unit_cny is not None and fx is not None and fx > 0
        else None
    )
    wfs = cost.wfs_fee_unit_usd * quantity if cost.wfs_fee_unit_usd is not None else None
    storage = (
        cost.storage_fee_unit_usd * quantity if cost.storage_fee_unit_usd is not None else None
    )
    return purchase, first_leg, wfs, storage


def _low_price_delivery_surcharge(
    sales_amount: Decimal,
    sales_qty: Decimal,
) -> Decimal:
    """Walmart low-price delivery surcharge.

    Business rule:
    - Use paid sales unit price after samples.
    - If average paid unit price is lower than 10 USD, add 1 USD per paid unit.
    - Sample-only rows and zero-quantity rows do not trigger this surcharge.
    """

    return lp.average_fee(sales_amount, sales_qty)


def _estimated_refund_sales_amount(
    sales_amount: Decimal,
    sales_qty: Decimal,
    return_qty: Decimal,
) -> Decimal | None:
    """Estimate refunded sales value from paid average unit price."""

    if return_qty <= 0:
        return Decimal("0")
    if sales_qty <= 0:
        return None
    return sales_amount / sales_qty * return_qty


def _net_commission_after_refund(
    sales_amount: Decimal,
    refund_amount: Decimal,
    commission_rate: Decimal,
) -> Decimal:
    """Commission cost after refunded sales get their platform commission returned."""

    return max(sales_amount - refund_amount, Decimal("0")) * commission_rate


def _cost_loss_total(
    cost: DailySalesCostResolution | None,
    quantity: Decimal,
) -> Decimal | None:
    """Display amount for sample/refund rows using local_sku matched total cost.

    Business rule:
    amount = quantity * (purchase + first-leg + WFS + storage).
    Matching is intentionally only by the row local_sku through load_daily_sales_costs().
    If local_sku has no complete cost, keep NULL so the frontend shows unmatched.
    """

    if quantity <= 0:
        return Decimal("0")
    if cost is None:
        return None

    purchase, first_leg, wfs, storage = _cost_totals(cost, quantity)
    components = (purchase, first_leg, wfs, storage)
    if any(value is None for value in components):
        return None

    return sum(components, Decimal("0"))


def _potential_sample_candidate(
    row: Mapping[str, Any], item: Mapping[str, Any] | None = None
) -> bool:
    """Only identify lines eligible for quarantine, never verify samples."""
    order_total = _money_decimal(_nested_first(row, "transaction_info", "order_total_amount"))
    if order_total == Decimal("0"):
        return True
    if item is None:
        return False
    item_price = _money_decimal(item.get("item_price_amount"))
    discount = _money_decimal(item.get("discount_amount"))
    return (
        item_price is not None
        and item_price > 0
        and discount is not None
        and abs(discount) >= item_price - Decimal("0.01")
    )


class DataPagesRealSyncRunner(BusinessRulesRunner):
    """#113 runner: one Daily Sales truth with Product Management cost semantics."""

    def _write_sample_orders(self, rows: Iterable[dict[str, Any]]) -> int:
        normalized: list[dict[str, Any]] = []
        for row in rows:
            copied = dict(row)
            transaction_info = row.get("transaction_info")
            if isinstance(transaction_info, list):
                normalized_transactions: list[object] = []
                for transaction in transaction_info:
                    if not isinstance(transaction, dict):
                        normalized_transactions.append(transaction)
                        continue
                    transaction_copy = dict(transaction)
                    parsed_total = _money_decimal(transaction.get("order_total_amount"))
                    if parsed_total is not None:
                        transaction_copy["order_total_amount"] = parsed_total
                    normalized_transactions.append(transaction_copy)
                copied["transaction_info"] = normalized_transactions
            normalized.append(copied)
        return super()._write_sample_orders(normalized)

    def _write_orders(self, rows: Iterable[dict[str, Any]]) -> int:
        """Adopt one current row per immutable provider line without deleting history."""
        from app.modules.warehouse_wfs.lingxing_order_price import from_order

        count = 0
        for row in rows:
            order_id = _field(row, "global_order_no", "order_id", "platform_order_no")
            item_rows = row.get("item_info") if isinstance(row.get("item_info"), list) else [row]
            if not order_id:
                if _potential_sample_candidate(row):
                    self.summary.order_unresolved_rows += 1
                    continue
                raise DataPagesRealSyncError("DATA_PAGES_ORDER_IDENTITY_MISSING")
            store_id = _field(row, "store_id")
            if not store_id:
                if _potential_sample_candidate(row):
                    self.summary.order_unresolved_rows += 1
                    continue
                raise DataPagesRealSyncError("DATA_PAGES_ORDER_STORE_ID_MISSING")
            if not item_rows:
                if _potential_sample_candidate(row):
                    self.summary.order_unresolved_rows += 1
                    continue
                raise DataPagesRealSyncError("DATA_PAGES_ORDER_ITEMS_MISSING")
            purchase_date = _order_purchase_date_la(row.get("global_purchase_time"))
            if purchase_date != self.business_date:
                raise DataPagesRealSyncError("DATA_PAGES_ORDER_PURCHASE_DATE_MISMATCH")
            for ordinal, item in enumerate(item_rows):
                if not isinstance(item, dict):
                    if _potential_sample_candidate(row):
                        self.summary.order_unresolved_rows += 1
                        continue
                    raise DataPagesRealSyncError("DATA_PAGES_ORDER_ITEM_INVALID")
                line_id = _field(item, "order_item_no", "global_item_no", "id")
                if not line_id:
                    if _potential_sample_candidate(row, item):
                        self.summary.order_unresolved_rows += 1
                        continue
                    raise DataPagesRealSyncError("DATA_PAGES_ORDER_LINE_IDENTITY_MISSING")
                identity_hash = _order_identity_hash(
                    self.source_account_ref,
                    store_id,
                    order_id,
                    line_id,
                )
                fact_id = str(uuid4())
                provider_item_id = _field(item, "item_id", "platform_product_id")
                values: dict[str, object] = {
                    "id": fact_id,
                    "source_account_ref": self.source_account_ref,
                    "store_id": store_id,
                    "source_order_id": order_id,
                    "source_order_line_id": line_id,
                    "platform_order_no": _field(item, "platform_order_no")
                    or _field(row, "platform_order_no"),
                    "reference_no": _field(row, "reference_no", "referenceNo"),
                    # source_line_hash identifies this immutable physical
                    # observation; canonical_identity_hash identifies the
                    # provider line across every physical version.
                    "source_line_hash": _stable_hash(
                        {"canonical_identity_hash": identity_hash, "fact_id": fact_id}
                    ),
                    "canonical_identity_hash": identity_hash,
                    "source_line_ordinal": ordinal,
                    # Keep provider evidence separate from the effective Item ID.
                    # Listing resolution may fill item_id later, but it must never
                    # make a provider NULL look like a provider-side change.
                    "provider_item_id": provider_item_id,
                    "item_id": provider_item_id,
                    "item_id_resolution_source": (
                        "provider" if provider_item_id is not None else None
                    ),
                    "msku": _field(item, "msku"),
                    "local_sku": _field(item, "local_sku", "sku"),
                    "quantity": _decimal(item.get("quantity")),
                    "source_purchase_at_raw": _field(row, "global_purchase_time"),
                    "business_date_la": self.business_date,
                    "order_status_raw": _field(row, "status"),
                    "order_sub_status_raw": _field(row, "status_sub"),
                    "flow_node_raw": _field(row, "flow_node"),
                    "lingxing_unit_price_usd": from_order(row, item),
                    "sales_revenue_amount": _money_decimal(item.get("sales_revenue_amount")),
                    "sales_revenue_currency_code": _field(row, "amount_currency") or "USD",
                    "order_total_amount": _money_decimal(
                        _nested_first(row, "transaction_info", "order_total_amount")
                    ),
                    "order_total_currency_code": _field(row, "amount_currency") or "USD",
                    "discount_amount": _money_decimal(item.get("discount_amount")),
                    "discount_currency_code": _field(row, "amount_currency") or "USD",
                    "is_sample_order": False,
                    **_timestamps(),
                }
                # Serialize competing writers for exactly this provider identity.
                self.session.execute(
                    text("select pg_advisory_xact_lock(hashtextextended(:identity_hash,0))"),
                    {"identity_hash": identity_hash},
                )
                existing = (
                    self.session.execute(
                        text(
                            "select id,source_line_hash,canonical_identity_hash,is_identity_current,"
                            "platform_order_no,reference_no,provider_item_id,item_id,"
                            "item_id_resolution_source,msku,local_sku,"
                            "quantity,source_purchase_at_raw,business_date_la,order_status_raw,"
                            "order_sub_status_raw,flow_node_raw,lingxing_unit_price_usd,sales_revenue_amount,"
                            "sales_revenue_currency_code,order_total_amount,"
                            "order_total_currency_code,discount_amount,discount_currency_code,"
                            "synced_at,created_at,updated_at "
                            "from fact_walmart_order_items where source_account_ref=:source_account_ref "
                            "and store_id=:store_id and source_order_id=:source_order_id "
                            "and source_order_line_id=:source_order_line_id "
                            "order by is_identity_current desc,created_at asc,id asc for update"
                        ),
                        values,
                    )
                    .mappings()
                    .all()
                )
                current_rows = [row for row in existing if bool(row["is_identity_current"])]
                if len(current_rows) > 1:
                    raise DataPagesRealSyncError("DATA_PAGES_ORDER_CURRENT_IDENTITY_CONFLICT")

                current = current_rows[0] if current_rows else None
                if (
                    current is not None
                    and current["item_id_resolution_source"] in LISTING_ITEM_ID_RESOLUTION_SOURCES
                    and provider_item_id is not None
                    and current["item_id"] != provider_item_id
                ):
                    raise DataPagesRealSyncError("DATA_PAGES_ORDER_ITEM_ID_RESOLUTION_CONFLICT")
                comparison = dict(current) if current is not None else {}
                if current is not None and comparison.get("lingxing_unit_price_usd") is None:
                    comparison["lingxing_unit_price_usd"] = values["lingxing_unit_price_usd"]
                if current is not None and not _changed_order_fields(comparison, values):
                    # A successful identical observation advances freshness,
                    # not the business-update timestamp.
                    self.session.execute(
                        text(
                            "update fact_walmart_order_items set synced_at=:synced_at,lingxing_unit_price_usd=coalesce(lingxing_unit_price_usd,:raw_usd) "
                            "where id=cast(:current_id as uuid)"
                        ),
                        {
                            "synced_at": values["synced_at"],
                            "current_id": str(current["id"]),
                            "raw_usd": values["lingxing_unit_price_usd"],
                        },
                    )
                    count += 1
                    continue

                prior_rows = [current] if current is not None else existing
                if current is not None:
                    # Business columns stay untouched: the former current row
                    # becomes the immutable prior physical version.
                    self.session.execute(
                        text(
                            "update fact_walmart_order_items set is_identity_current=false "
                            "where id=cast(:current_id as uuid)"
                        ),
                        {"current_id": str(current["id"])},
                    )

                self.session.execute(
                    text(
                        "insert into fact_walmart_order_items "
                        "(id,source_account_ref,store_id,source_order_id,source_order_line_id,"
                        "platform_order_no,reference_no,source_line_hash,canonical_identity_hash,"
                        "is_identity_current,source_line_ordinal,provider_item_id,item_id,"
                        "item_id_resolution_source,msku,local_sku,"
                        "quantity,source_purchase_at_raw,business_date_la,order_status_raw,order_sub_status_raw,"
                        "flow_node_raw,lingxing_unit_price_usd,sales_revenue_amount,sales_revenue_currency_code,order_total_amount,"
                        "order_total_currency_code,discount_amount,discount_currency_code,is_sample_order,"
                        "synced_at,created_at,updated_at) values "
                        "(:id,:source_account_ref,:store_id,:source_order_id,:source_order_line_id,"
                        ":platform_order_no,:reference_no,:source_line_hash,:canonical_identity_hash,true,"
                        ":source_line_ordinal,:provider_item_id,:item_id,"
                        ":item_id_resolution_source,:msku,"
                        ":local_sku,:quantity,:source_purchase_at_raw,:business_date_la,:order_status_raw,"
                        ":order_sub_status_raw,:flow_node_raw,:lingxing_unit_price_usd,:sales_revenue_amount,:sales_revenue_currency_code,"
                        ":order_total_amount,:order_total_currency_code,:discount_amount,:discount_currency_code,"
                        ":is_sample_order,:synced_at,:created_at,:updated_at)"
                    ),
                    values,
                )

                observed_snapshot_hash = _stable_hash(_order_snapshot(values))
                for prior in prior_rows:
                    prior_values = dict(prior)
                    prior_snapshot_hash = _stable_hash(_order_snapshot(prior_values))
                    changed_fields = _changed_order_fields(prior_values, values)
                    if not changed_fields:
                        continue
                    self.session.execute(
                        text(
                            "insert into audit_walmart_order_item_conflicts "
                            "(id,canonical_identity_hash,source_account_ref,store_id,"
                            "source_order_id,source_order_line_id,prior_fact_id,canonical_fact_id,"
                            "prior_snapshot_hash,observed_snapshot_hash,differing_fields_json,"
                            "resolution_status,observed_at,created_at) values "
                            "(:audit_id,:canonical_identity_hash,:source_account_ref,:store_id,"
                            ":source_order_id,:source_order_line_id,:prior_fact_id,:canonical_fact_id,"
                            ":prior_snapshot_hash,:observed_snapshot_hash,"
                            "cast(:differing_fields_json as jsonb),'observed',:updated_at,:created_at) "
                            "on conflict (canonical_identity_hash,prior_fact_id,"
                            "canonical_fact_id) do nothing"
                        ),
                        {
                            **values,
                            "audit_id": str(uuid4()),
                            "prior_fact_id": str(prior["id"]),
                            "canonical_fact_id": values["id"],
                            "prior_snapshot_hash": prior_snapshot_hash,
                            "observed_snapshot_hash": observed_snapshot_hash,
                            "differing_fields_json": _json(changed_fields),
                        },
                    )
                count += 1
        return count

    def _resolve_order_items(self) -> int:
        """Resolve and count only canonical rows; legacy versions remain read-only evidence."""

        now = _now()
        self.session.execute(
            text(
                "with candidates as (select o.id, "
                "(select count(*) from dim_walmart_listings l where l.source_account_ref=:account "
                "and l.store_id=o.store_id and trim(l.local_sku)=trim(o.local_sku)) sku_count, "
                "(select min(l.item_id) from dim_walmart_listings l where l.source_account_ref=:account "
                "and l.store_id=o.store_id and trim(l.local_sku)=trim(o.local_sku)) sku_item, "
                "(select count(*) from dim_walmart_listings l where l.source_account_ref=:account "
                "and l.store_id=o.store_id and trim(l.local_sku)=trim(o.local_sku) "
                "and trim(l.msku)=trim(o.msku)) exact_count, "
                "(select min(l.item_id) from dim_walmart_listings l where l.source_account_ref=:account "
                "and l.store_id=o.store_id and trim(l.local_sku)=trim(o.local_sku) "
                "and trim(l.msku)=trim(o.msku)) exact_item "
                "from fact_walmart_order_items o where o.source_account_ref=:account "
                "and o.business_date_la=:day and o.is_identity_current=true and o.item_id is null), "
                "resolved as (select id,case when sku_count=1 then sku_item "
                "when sku_count>1 and exact_count=1 then exact_item else null end item_id,"
                "case when sku_count=1 then 'listing_local_sku_unique' "
                "when sku_count>1 and exact_count=1 then 'listing_local_sku_msku_unique' "
                "else null end resolution_source from candidates) "
                "update fact_walmart_order_items o set item_id=r.item_id,"
                "item_id_resolution_source=r.resolution_source,updated_at=:now "
                "from resolved r where o.id=r.id and r.item_id is not null"
            ),
            {"account": self.source_account_ref, "day": self.business_date, "now": now},
        )
        return int(
            self.session.execute(
                text(
                    "select count(*) from fact_walmart_order_items "
                    "where source_account_ref=:account and business_date_la=:day "
                    "and is_identity_current=true and item_id is null"
                ),
                {"account": self.source_account_ref, "day": self.business_date},
            ).scalar_one()
        )

    def _match_refund_order_line(self, refund: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """Match one refund only when order identity and store+item+MSKU are exact."""

        customer_order_id = _text_or_none(refund.get("customer_order_id"))
        purchase_order_id = _text_or_none(refund.get("purchase_order_id"))
        store_id = _text_or_none(refund.get("store_id"))
        item_id = _text_or_none(refund.get("item_id"))
        msku = _text_or_none(refund.get("msku"))
        if (
            (not customer_order_id and not purchase_order_id)
            or not store_id
            or not item_id
            or not msku
        ):
            return None

        rows = (
            self.session.execute(
                text(
                    "select id,source_order_id,source_order_line_id,platform_order_no,reference_no,"
                    "store_id,item_id,msku,local_sku,"
                    "is_identity_current,"
                    "quantity,sales_revenue_amount,sales_revenue_currency_code,business_date_la "
                    "from fact_walmart_order_items where source_account_ref=:account and ("
                    "(cast(:customer_order_id as text) is not null and ("
                    "source_order_id=cast(:customer_order_id as text) or reference_no=cast(:customer_order_id as text))) or "
                    "(cast(:purchase_order_id as text) is not null and ("
                    "source_order_id=cast(:purchase_order_id as text) or platform_order_no=cast(:purchase_order_id as text)))) "
                    "and store_id=cast(:store_id as text) "
                    "and item_id=cast(:item_id as text) "
                    "and trim(msku)=trim(cast(:msku as text)) "
                    "order by is_identity_current desc,business_date_la desc nulls last,"
                    "updated_at desc limit 2"
                ),
                {
                    "account": self.source_account_ref,
                    "customer_order_id": customer_order_id,
                    "purchase_order_id": purchase_order_id,
                    "store_id": store_id,
                    "item_id": item_id,
                    "msku": msku,
                },
            )
            .mappings()
            .all()
        )
        current_rows = [row for row in rows if bool(row["is_identity_current"])]
        candidates = current_rows or rows
        return candidates[0] if len(candidates) == 1 else None

    def _refresh_daily_sales_mart(self) -> int:
        """Build the auditable paid-sales truth and snapshot all effective cost inputs."""
        from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

        lock_sem_mart(self.session, self.source_account_ref, self.business_date)
        from app.modules.integration_sync.wfs_rebuild_guard import snapshot, verify

        import json
        from .ad_spend_guard import paid_conflicts

        scope = (self.session, self.source_account_ref, self.business_date)
        conflicts = paid_conflicts(*scope, self.business_date)
        blocked = json.dumps([dict(aid=aid, kind=kind) for _, aid, kind in conflicts])
        previous, history = snapshot(*scope)
        prior_charges = (
            lp.previous_day(*scope) if previous or release_policy.use_order_prices() else {}
        )
        now = _now()
        unsupported_verified = int(
            self.session.execute(
                text(
                    "select count(*) from fact_walmart_sample_order_items "
                    "where source_account_ref=:account and business_date_utc_minus_7=:day "
                    "and is_valid_sample=true and sample_rule_version not in "
                    "(:historical_sample_rule_version,:verified_sample_rule_version,'owner-approved-raw-zero-full-discount-v1')"
                ),
                {
                    "account": self.source_account_ref,
                    "day": self.business_date,
                    "historical_sample_rule_version": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                    "verified_sample_rule_version": VERIFIED_SAMPLE_RULE_VERSION,
                },
            ).scalar_one()
        )
        if unsupported_verified:
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SAMPLE_RULE_VERSION_UNSUPPORTED",
                business_date=self.business_date,
            )
        sem_source = load_sem_day_source(self.session, self.source_account_ref, self.business_date)
        reset_sample_dispute_current(
            self.session,
            source_account_ref=self.source_account_ref,
            business_date=self.business_date,
        )
        self.session.execute(
            text(
                "delete from mart_daily_sales_item_day where source_account_ref=:account "
                "and business_date_la=:day"
            ),
            {"account": self.source_account_ref, "day": self.business_date},
        )
        self.session.execute(
            sem_mart_insert_statement(
                text(
                    "with s as (select business_date_la,source_account_ref,store_id,item_id,trim(msku) msku,"
                    "max(local_sku) local_sku,max(product_name) product_name,"
                    "sum(coalesce(sales_qty,0)) sales_qty,sum(coalesce(order_count,0)) order_count,"
                    "sum(coalesce(sales_amount,0)) sales_amount,coalesce(max(sales_currency_code),'USD') currency_code "
                    "from fact_walmart_sales_item_daily where source_account_ref=:account and business_date_la=:day "
                    "and allocation_status='direct' and store_id is not null and item_id is not null "
                    "and msku is not null and trim(msku)<>'' group by 1,2,3,4,5),"
                    "a as (select business_date_la,source_account_ref,store_id,item_id,trim(msku) msku,"
                    "sum(coalesce(ad_spend_amount,0)) ad_spend from fact_walmart_ad_item_sp_daily "
                    "where source_account_ref=:account and business_date_la=:day and store_id is not null "
                    "and not exists (select from jsonb_to_recordset(cast(:blocked as jsonb)) "
                    "as b(aid text,kind text) where b.aid=advertiser_id "
                    "and b.kind is not distinct from ad_type) "
                    "and item_id is not null and msku is not null and trim(msku)<>'' group by 1,2,3,4,5 "
                    "having sum(coalesce(ad_spend_amount,0))>0),"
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
                    "sem_campaign_map as materialized (select store_id,campaign_id,min(parsed_item_id) mapped_item_id "
                    "from (select store_id,nullif(row_json ->> 'Campaign ID','') campaign_id,"
                    "(regexp_match(row_json ->> 'Campaign Name','(^|[^0-9])([0-9]{11})([^0-9]|$)'))[2] parsed_item_id "
                    "from legacy_mirror.raw_walmart_sem_csv where csv_type='sem_daily') h "
                    "where campaign_id is not null and parsed_item_id is not null "
                    "group by store_id,campaign_id having count(distinct parsed_item_id)=1),"
                    "sem as (select s.sem_date,s.store_id,coalesce(s.parsed_item_id,m.mapped_item_id) item_id,"
                    "sum(s.spend) sem_ad_spend from sem_latest s left join sem_campaign_map m "
                    "on m.store_id=s.store_id and m.campaign_id=s.campaign_id "
                    "where coalesce(s.parsed_item_id,m.mapped_item_id) is not null and s.spend>=0 "
                    "group by s.sem_date,s.store_id,coalesce(s.parsed_item_id,m.mapped_item_id)),"
                    "sem_resolved as (select sem.sem_date,sem.store_id,sem.item_id,l.msku,"
                    "sem.sem_ad_spend from sem join ("
                    "select store_id,item_id,min(trim(msku)) msku "
                    "from dim_walmart_listings "
                    "where source_account_ref=:account and nullif(trim(msku),'') is not null "
                    "group by store_id,item_id having count(distinct trim(msku))=1"
                    ") l on l.store_id=sem.store_id and l.item_id=sem.item_id),"
                    "r as (select r.source_account_ref,r.purchase_time_at::date business_date_la,"
                    "r.store_id,r.item_id,trim(r.msku) msku,max(r.local_sku) local_sku,"
                    "sum(coalesce(r.return_qty,0)) return_qty,"
                    "sum(coalesce(r.refund_amount,0)) provider_refund_amount "
                    "from after_sales_refund_items r "
                    "where r.source_account_ref=:account and r.platform_code='walmart' "
                    "and r.refund_effective=true and r.purchase_time_at is not null "
                    "and r.purchase_time_at::date=:day "
                    "and r.store_id is not null and r.item_id is not null "
                    "and r.msku is not null and trim(r.msku)<>'' "
                    "and exists (select 1 from fact_walmart_sales_item_daily sale_day "
                    "where sale_day.source_account_ref=r.source_account_ref "
                    "and sale_day.business_date_la=r.purchase_time_at::date "
                    "and sale_day.allocation_status='direct') group by 1,2,3,4,5),"
                    "sample as (select s.source_account_ref,s.business_date_utc_minus_7 business_date_la,"
                    "s.store_id,s.item_id,trim(s.msku) msku,max(s.local_sku) local_sku,"
                    "count(distinct s.platform_order_no) sample_order_count,"
                    "sum(coalesce(s.quantity,0)) sample_qty,"
                    "sum(coalesce(s.unit_price_amount,0)*coalesce(s.quantity,0)) sample_amount "
                    "from fact_walmart_sample_order_items s "
                    "where s.source_account_ref=:account and s.business_date_utc_minus_7=:day "
                    "and s.is_valid_sample=true and s.sample_rule_version in "
                    "(:historical_sample_rule_version,:verified_sample_rule_version,'owner-approved-raw-zero-full-discount-v1') "
                    "and s.store_id is not null and s.item_id is not null "
                    "and s.msku is not null and trim(s.msku)<>'' and exists ("
                    "select 1 from dim_walmart_listings l where l.source_account_ref=s.source_account_ref "
                    "and l.store_id=s.store_id and l.item_id=s.item_id and trim(l.msku)=trim(s.msku)) "
                    "group by 1,2,3,4,5),"
                    "sample_checked as (select sample.*,(sample.sample_qty>coalesce(s.sales_qty,0) or sample.sample_amount>coalesce(s.sales_amount,0)) sample_disputed from sample left join s on s.source_account_ref=sample.source_account_ref and s.business_date_la=sample.business_date_la and s.store_id=sample.store_id and s.item_id=sample.item_id and s.msku=sample.msku),"
                    "k as (select business_date_la,source_account_ref,store_id,item_id,msku from s union "
                    "select business_date_la,source_account_ref,store_id,item_id,msku from a union "
                    "select business_date_la,source_account_ref,store_id,item_id,msku from r union "
                    "select business_date_la,source_account_ref,store_id,item_id,msku from sample "
                    "union select sem_date,:account,store_id,item_id,msku from sem_resolved),"
                    "commission_seed as (select 1 as unused) "
                    "insert into mart_daily_sales_item_day "
                    "(id,business_date_la,source_account_ref,platform_code,store_id,store_name,item_id,msku,local_sku,"
                    "local_name,title,picture_url,owner_ref,gross_sales_qty,gross_order_count,gross_sales_amount,"
                    "sample_order_count,sample_qty,cost_quantity,sales_qty,order_count,sales_amount,sales_currency_code,"
                    "sample_amount,sales_amount_excluding_sample,return_qty,refund_amount,refund_currency_code,"
                    "ad_spend_amount,sem_ad_spend_amount,ad_spend_currency_code,ad_ratio,wfs_available_quantity,commission_rate,"
                    "commission_rule_version_id,commission_fee_amount,commission_fee_currency_code,commission_source,"
                    "cost_status,missing_cost_codes_json,calculation_warnings_json,sales_7d_trend_json,"
                    "source_lineage_json,calc_version,calculated_at,created_at,updated_at) "
                    "select gen_random_uuid(),k.business_date_la,k.source_account_ref,coalesce(l.platform_code,'walmart'),"
                    "k.store_id,l.store_name,k.item_id,k.msku,"
                    "coalesce(nullif(trim(l.local_sku),''),nullif(trim(s.local_sku),''),nullif(trim(r.local_sku),''),"
                    "nullif(trim(sample.local_sku),''),k.item_id),coalesce(l.local_name,s.product_name),"
                    "l.title,l.picture_url,null,coalesce(s.sales_qty,0),coalesce(s.order_count,0),coalesce(s.sales_amount,0),"
                    "coalesce(sample.sample_order_count,0),coalesce(sample.sample_qty,0),"
                    "case when coalesce(sample.sample_disputed,false) then coalesce(s.sales_qty,0) else greatest(coalesce(s.sales_qty,0)-coalesce(sample.sample_qty,0),0)+coalesce(sample.sample_qty,0) end,"
                    "case when coalesce(sample.sample_disputed,false) then coalesce(s.sales_qty,0) else greatest(coalesce(s.sales_qty,0)-coalesce(sample.sample_qty,0),0) end,"
                    "case when coalesce(sample.sample_disputed,false) then coalesce(s.order_count,0) else greatest(coalesce(s.order_count,0)-coalesce(sample.sample_order_count,0),0) end,"
                    "case when coalesce(sample.sample_disputed,false) then coalesce(s.sales_amount,0) else greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0),0) end,"
                    "coalesce(s.currency_code,'USD'),coalesce(sample.sample_amount,0),"
                    "case when coalesce(sample.sample_disputed,false) then coalesce(s.sales_amount,0) else greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0),0) end,"
                    "coalesce(r.return_qty,0),"
                    "case when coalesce(sample.sample_disputed,false) then null "
                    "when coalesce(r.return_qty,0)>0 "
                    "and greatest(coalesce(s.sales_qty,0)-coalesce(sample.sample_qty,0),0)>0 "
                    "then greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0),0)"
                    "/nullif(greatest(coalesce(s.sales_qty,0)-coalesce(sample.sample_qty,0),0),0)"
                    "*coalesce(r.return_qty,0) "
                    "when coalesce(r.return_qty,0)>0 then null else 0 end,'USD',"
                    "coalesce(a.ad_spend,0),coalesce(sem.sem_ad_spend,0),'USD',"
                    "case when coalesce(sample.sample_disputed,false) then null "
                    "when greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0),0)>0 "
                    "then (coalesce(a.ad_spend,0)+coalesce(sem.sem_ad_spend,0))/greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0),0) "
                    "else null end,inv.wfs_available_quantity,coalesce(commission.commission_rate,:default_commission_rate),commission.rule_id,"
                    "case when coalesce(sample.sample_disputed,false) then null else greatest(coalesce(s.sales_amount,0)-coalesce(sample.sample_amount,0),0) end"
                    "*coalesce(commission.commission_rate,:default_commission_rate),coalesce(s.currency_code,'USD'),"
                    "case when commission.rule_id is null then 'default_15_percent' "
                    "when commission.rule_scope='item' then 'item_commission_rule' "
                    "when commission.rule_scope='price_range' then 'price_range_commission_rule' "
                    "else 'store_commission_rule' end,"
                    "'missing','[\"product_management_cost_pending\"]'::jsonb,'[]'::jsonb,'[]'::jsonb,"
                    "jsonb_build_object('runner',cast(:runner as text),"
                    "'basis','sale_stat_union_positive_ad_spend_union_refund_union_sample',"
                    "'match_key','store_id+item_id+msku','refund_basis','after_sales_refund_items',"
                    "'refund_date_basis','purchase_time_at',"
                    "'refund_amount_basis','avg_paid_sales_price_x_return_qty',"
                    "'provider_refund_amount',coalesce(r.provider_refund_amount,0),"
                    "'sample_order_count',coalesce(sample.sample_order_count,0),'sample_qty',coalesce(sample.sample_qty,0),"
                    "'commission_rule_version',commission.rule_version,"
                    "'commission_rule_scope',commission.rule_scope,"
                    "'commission_rule_item_id',commission.item_id,"
                    "'commission_rule_price_min',commission.price_min_amount,"
                    "'commission_rule_price_max',commission.price_max_amount),"
                    "cast(:runner as text),:now,:now,:now from k "
                    "left join s on s.source_account_ref=k.source_account_ref and s.business_date_la=k.business_date_la "
                    "and s.store_id=k.store_id and s.item_id=k.item_id and s.msku=k.msku "
                    "left join a on a.source_account_ref=k.source_account_ref and a.business_date_la=k.business_date_la "
                    "and a.store_id=k.store_id and a.item_id=k.item_id and a.msku=k.msku "
                    "left join sem_resolved sem on sem.sem_date=k.business_date_la "
                    "and sem.store_id=k.store_id and sem.item_id=k.item_id "
                    "and sem.msku=k.msku "
                    "left join r on r.source_account_ref=k.source_account_ref and r.business_date_la=k.business_date_la "
                    "and r.store_id=k.store_id and r.item_id=k.item_id and r.msku=k.msku "
                    "left join sample_checked sample on sample.source_account_ref=k.source_account_ref "
                    "and sample.business_date_la=k.business_date_la and sample.store_id=k.store_id "
                    "and sample.item_id=k.item_id and sample.msku=k.msku "
                    "left join dim_walmart_listings l on l.source_account_ref=k.source_account_ref "
                    "and l.store_id=k.store_id and l.item_id=k.item_id and trim(l.msku)=k.msku "
                    "left join fact_walmart_listing_inventory_daily inv on "
                    "inv.source_account_ref=k.source_account_ref and inv.snapshot_date_la=k.business_date_la "
                    "and inv.store_id=k.store_id and inv.item_id=k.item_id "
                    "left join lateral ("
                    "select rule.id rule_id,rule.commission_rate,rule.rule_version,rule.rule_scope,"
                    "rule.item_id,rule.price_min_amount,rule.price_max_amount "
                    "from ref_store_commission_rule_versions rule "
                    "where rule.source_account_ref=k.source_account_ref "
                    "and rule.platform_code='walmart' "
                    "and rule.store_id=k.store_id "
                    "and rule.is_active=true "
                    "and rule.effective_from<=k.business_date_la "
                    "and (rule.effective_to is null or rule.effective_to>k.business_date_la) "
                    "and ("
                    "rule.rule_scope='store' "
                    "or (rule.rule_scope='item' and rule.item_id=k.item_id) "
                    "or (rule.rule_scope='price_range' "
                    "and (rule.price_min_amount is null or (coalesce(s.sales_amount,0)/nullif(coalesce(s.sales_qty,0),0))>=rule.price_min_amount) "
                    "and (rule.price_max_amount is null or (coalesce(s.sales_amount,0)/nullif(coalesce(s.sales_qty,0),0))<rule.price_max_amount))"
                    ") "
                    "order by case rule.rule_scope when 'item' then 1 when 'price_range' then 2 when 'store' then 3 else 99 end,"
                    "rule.priority asc,rule.effective_from desc,rule.created_at desc "
                    "limit 1"
                    ") commission on true"
                ),
                sem_source,
            ),
            {
                **(sem_source.bindings() if sem_source is not None else {}),
                "blocked": blocked,
                "account": self.source_account_ref,
                "day": self.business_date,
                "runner": DAILY_SALES_V2_VERSION,
                "historical_sample_rule_version": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                "verified_sample_rule_version": VERIFIED_SAMPLE_RULE_VERSION,
                "default_commission_rate": DEFAULT_STORE_COMMISSION_RATE,
                "now": now,
            },
        )

        # Current SKU cost inputs use the FX rate of the sales business month.
        costs = load_daily_sales_costs(
            self.session,
            source_account_ref=self.source_account_ref,
            business_date=self.business_date,
        )

        history_7d_start = self.business_date - timedelta(days=7)
        history_7d_end = self.business_date - timedelta(days=1)
        history_30d_start = self.business_date - timedelta(days=29)

        history_7d_days = int(
            self.session.execute(
                text(
                    "select count(distinct business_date_la) from fact_walmart_sales_item_daily "
                    "where source_account_ref=:account and allocation_status='direct' "
                    "and business_date_la between :start_day and :end_day"
                ),
                {
                    "account": self.source_account_ref,
                    "start_day": history_7d_start,
                    "end_day": history_7d_end,
                },
            ).scalar_one()
            or 0
        )
        history_30d_days = int(
            self.session.execute(
                text(
                    "select count(distinct business_date_la) from fact_walmart_sales_item_daily "
                    "where source_account_ref=:account and allocation_status='direct' "
                    "and business_date_la between :start_day and :end_day"
                ),
                {
                    "account": self.source_account_ref,
                    "start_day": history_30d_start,
                    "end_day": self.business_date,
                },
            ).scalar_one()
            or 0
        )
        history_7d_complete = history_7d_days == 7
        history_30d_complete = history_30d_days == 30

        trend_map: dict[tuple[str, str, str, object], Decimal] = {}
        if history_7d_complete:
            trend_rows = (
                self.session.execute(
                    text(
                        "with sales as ("
                        "select business_date_la,store_id,item_id,trim(msku) msku,"
                        "sum(coalesce(sales_qty,0)) sales_qty,sum(coalesce(sales_amount,0)) sales_amount "
                        "from fact_walmart_sales_item_daily "
                        "where source_account_ref=:account and allocation_status='direct' "
                        "and business_date_la between :start_day and :end_day "
                        "and store_id is not null and item_id is not null "
                        "and msku is not null and trim(msku)<>'' group by 1,2,3,4),"
                        "sample as ("
                        "select business_date_utc_minus_7 business_date_la,store_id,item_id,trim(msku) msku,"
                        "sum(coalesce(quantity,0)) sample_qty,sum(coalesce(unit_price_amount,0)*coalesce(quantity,0)) sample_amount "
                        "from fact_walmart_sample_order_items "
                        "where source_account_ref=:account and is_valid_sample=true "
                        "and sample_rule_version in "
                        "(:historical_sample_rule_version,:verified_sample_rule_version,'owner-approved-raw-zero-full-discount-v1') "
                        "and business_date_utc_minus_7 between :start_day and :end_day "
                        "and store_id is not null and item_id is not null "
                        "and msku is not null and trim(msku)<>'' group by 1,2,3,4) "
                        "select sales.business_date_la,sales.store_id,sales.item_id,sales.msku,"
                        "case when coalesce(sample.sample_qty,0)>sales.sales_qty or coalesce(sample.sample_amount,0)>sales.sales_amount then sales.sales_qty else greatest(sales.sales_qty-coalesce(sample.sample_qty,0),0) end sales_qty "
                        "from sales left join sample on sample.business_date_la=sales.business_date_la "
                        "and sample.store_id=sales.store_id and sample.item_id=sales.item_id "
                        "and sample.msku=sales.msku"
                    ),
                    {
                        "account": self.source_account_ref,
                        "start_day": history_7d_start,
                        "end_day": history_7d_end,
                        "historical_sample_rule_version": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                        "verified_sample_rule_version": VERIFIED_SAMPLE_RULE_VERSION,
                    },
                )
                .mappings()
                .all()
            )
            for trend_row in trend_rows:
                trend_map[
                    (
                        str(trend_row["store_id"]),
                        str(trend_row["item_id"]),
                        str(trend_row["msku"]),
                        trend_row["business_date_la"],
                    )
                ] = _decimal(trend_row["sales_qty"]) or Decimal("0")

        rolling_map: dict[tuple[str, str, str], tuple[Decimal, Decimal]] = {}
        if history_30d_complete:
            rolling_sales_rows = (
                self.session.execute(
                    text(
                        "with sales as ("
                        "select business_date_la,store_id,item_id,trim(msku) msku,"
                        "sum(coalesce(sales_qty,0)) sales_qty,sum(coalesce(sales_amount,0)) sales_amount "
                        "from fact_walmart_sales_item_daily "
                        "where source_account_ref=:account and allocation_status='direct' "
                        "and business_date_la between :start_day and :end_day "
                        "and store_id is not null and item_id is not null "
                        "and msku is not null and trim(msku)<>'' group by 1,2,3,4),"
                        "sample as ("
                        "select business_date_utc_minus_7 business_date_la,store_id,item_id,trim(msku) msku,"
                        "sum(coalesce(quantity,0)) sample_qty,sum(coalesce(unit_price_amount,0)*coalesce(quantity,0)) sample_amount "
                        "from fact_walmart_sample_order_items "
                        "where source_account_ref=:account and is_valid_sample=true "
                        "and sample_rule_version in "
                        "(:historical_sample_rule_version,:verified_sample_rule_version,'owner-approved-raw-zero-full-discount-v1') "
                        "and business_date_utc_minus_7 between :start_day and :end_day "
                        "and store_id is not null and item_id is not null "
                        "and msku is not null and trim(msku)<>'' group by 1,2,3,4) "
                        "select sales.store_id,sales.item_id,sales.msku,"
                        "sum(case when coalesce(sample.sample_qty,0)>sales.sales_qty or coalesce(sample.sample_amount,0)>sales.sales_amount then sales.sales_qty else greatest(sales.sales_qty-coalesce(sample.sample_qty,0),0) end) sales_qty "
                        "from sales left join sample on sample.business_date_la=sales.business_date_la "
                        "and sample.store_id=sales.store_id and sample.item_id=sales.item_id "
                        "and sample.msku=sales.msku group by 1,2,3"
                    ),
                    {
                        "account": self.source_account_ref,
                        "start_day": history_30d_start,
                        "end_day": self.business_date,
                        "historical_sample_rule_version": HISTORICAL_VERIFIED_SAMPLE_RULE_VERSION,
                        "verified_sample_rule_version": VERIFIED_SAMPLE_RULE_VERSION,
                    },
                )
                .mappings()
                .all()
            )
            rolling_return_rows = (
                self.session.execute(
                    text(
                        "select r.store_id,r.item_id,trim(r.msku) msku,"
                        "sum(coalesce(r.return_qty,0)) return_qty "
                        "from after_sales_refund_items r "
                        "where r.source_account_ref=:account and r.platform_code='walmart' "
                        "and r.refund_effective=true and r.purchase_time_at is not null "
                        "and r.purchase_time_at::date between :start_day and :end_day "
                        "and r.store_id is not null and r.item_id is not null "
                        "and r.msku is not null and trim(r.msku)<>'' "
                        "and exists (select 1 from fact_walmart_sales_item_daily sale_day "
                        "where sale_day.source_account_ref=r.source_account_ref "
                        "and sale_day.business_date_la=r.purchase_time_at::date "
                        "and sale_day.allocation_status='direct') group by 1,2,3"
                    ),
                    {
                        "account": self.source_account_ref,
                        "start_day": history_30d_start,
                        "end_day": self.business_date,
                        "verified_sample_rule_version": VERIFIED_SAMPLE_RULE_VERSION,
                    },
                )
                .mappings()
                .all()
            )
            rolling_sales_map = {
                (str(row["store_id"]), str(row["item_id"]), str(row["msku"])): (
                    _decimal(row["sales_qty"]) or Decimal("0")
                )
                for row in rolling_sales_rows
            }
            rolling_return_map = {
                (str(row["store_id"]), str(row["item_id"]), str(row["msku"])): (
                    _decimal(row["return_qty"]) or Decimal("0")
                )
                for row in rolling_return_rows
            }
            rolling_map = {
                key: (rolling_return_map.get(key, Decimal("0")), sales_qty)
                for key, sales_qty in rolling_sales_map.items()
            }

        protected_rates = (
            history
            if previous or not release_policy.allow_wfs_period_write()
            else active_rates(*scope, True)
        )
        if ACTUAL_WFS_SALES_DATE_RELEASED:
            actual_wfs_map = load_actual_sales_costs(
                self.session,
                source_account_ref=self.source_account_ref,
                business_date=self.business_date,
            )
        else:
            # Preserve main #454: settlement-date fees are not sale-date costs.
            # Until release, use standard WFS fees only.
            actual_wfs_map = {}

        sample_state_rows = (
            self.session.execute(
                text(
                    "select store_id,item_id,trim(msku) msku,count(*) captured_lines,"
                    "count(*) filter (where is_cancelled=false and is_valid_sample=false) "
                    "pending_lines from fact_walmart_sample_order_items "
                    "where source_account_ref=:account and business_date_utc_minus_7=:day "
                    "and store_id is not null and item_id is not null "
                    "and msku is not null and trim(msku)<>'' group by 1,2,3"
                ),
                {"account": self.source_account_ref, "day": self.business_date},
            )
            .mappings()
            .all()
        )
        sample_state_map = {
            (str(row["store_id"]), str(row["item_id"]), str(row["msku"])): (
                int(row["captured_lines"]),
                int(row["pending_lines"]),
            )
            for row in sample_state_rows
        }

        mark_isolated_sample_finance(self.session, self.source_account_ref, self.business_date)
        mart_rows = (
            self.session.execute(
                text(
                    "select m.id,m.store_id,m.item_id,m.msku,m.local_sku,m.gross_sales_qty,"
                    "m.gross_order_count,m.gross_sales_amount,m.sample_order_count,m.sample_qty,m.sample_amount,"
                    "m.cost_quantity,m.sales_currency_code,m.platform_code,return_qty,m.sales_qty,m.sales_amount,m.refund_amount,m.ad_spend_amount,"
                    "m.sem_ad_spend_amount,m.commission_rate,m.commission_fee_amount,"
                    "m.calculation_warnings_json "
                    "from mart_daily_sales_item_day m where m.source_account_ref=:account and m.business_date_la=:day"
                ),
                {"account": self.source_account_ref, "day": self.business_date},
            )
            .mappings()
            .all()
        )

        from .data_pages_ad_spend_recovery import unallocated_spend

        pending_ads = unallocated_spend(*scope, conflicts=conflicts)
        for stmt, params in self._cost_rows(
            mart_rows,
            costs,
            protected_rates,
            now,
            actual_wfs_map,
            sample_state_map,
            history_7d_complete,
            history_30d_complete,
            rolling_map,
            trend_map,
            prior_charges=prior_charges,
            pending_ads=pending_ads,
        ):
            self.session.execute(stmt, params)

        provider_spend = _decimal(
            self.session.execute(
                text(
                    "select coalesce(sum(ad_spend_amount),0) from fact_walmart_ad_item_sp_daily "
                    "where source_account_ref=:account and business_date_la=:day "
                    "and not exists (select from jsonb_to_recordset(cast(:blocked as jsonb)) "
                    "as b(aid text,kind text) where b.aid=advertiser_id "
                    "and b.kind is not distinct from ad_type) "
                    "and store_id is not null and item_id is not null "
                    "and msku is not null and trim(msku)<>''"
                ),
                {"account": self.source_account_ref, "day": self.business_date, "blocked": blocked},
            ).scalar_one()
        ) or Decimal("0")
        mart_spend = _decimal(
            self.session.execute(
                text(
                    "select coalesce(sum(ad_spend_amount),0) from mart_daily_sales_item_day "
                    "where source_account_ref=:account and business_date_la=:day"
                ),
                {"account": self.source_account_ref, "day": self.business_date},
            ).scalar_one()
        ) or Decimal("0")
        if provider_spend != mart_spend:
            raise RuntimeError("DATA_PAGES_DAILY_SALES_AD_SPEND_MISMATCH")

        # SEM CSV is asynchronous and independent of standard Walmart SP ads.
        # Refuse to publish a MART that silently drops positive SEM expense,
        # including a missing Listing identity or a campaign mapping gap.
        if sem_source is not None:
            expected_sem = sem_source.expected
        else:
            expected_sem = _decimal(
                self.session.execute(
                    text(
                        "with task_candidates as (select distinct store_id,task_id,created_at "
                        "from legacy_mirror.raw_walmart_sem_csv where csv_type='sem_daily' "
                        "and row_json ->> 'Date'=cast(:day as text)), "
                        "latest_task as (select distinct on (store_id) store_id,task_id "
                        "from task_candidates order by store_id,created_at desc,task_id desc) "
                        "select coalesce(sum(coalesce(nullif(regexp_replace("
                        "coalesce(r.row_json ->> 'Spend',''),'[^0-9.-]','','g'),"
                        "'')::numeric,0)),0) "
                        "from legacy_mirror.raw_walmart_sem_csv r join latest_task lt "
                        "on lt.store_id=r.store_id and lt.task_id=r.task_id "
                        "where r.csv_type='sem_daily' and r.row_json ->> 'Date'=cast(:day as text) "
                        "and (exists (select 1 from dim_walmart_listings l "
                        "where l.source_account_ref=:account and l.store_id=r.store_id) "
                        "or exists (select 1 from dim_lingxing_stores st "
                        "where st.source_account_ref=:account and st.store_id=r.store_id))"
                    ),
                    {"account": self.source_account_ref, "day": self.business_date},
                ).scalar_one()
            ) or Decimal("0")
        booked_sem = _decimal(
            self.session.execute(
                text(
                    "select coalesce(sum(sem_ad_spend_amount),0) "
                    "from mart_daily_sales_item_day "
                    "where source_account_ref=:account and business_date_la=:day"
                ),
                {"account": self.source_account_ref, "day": self.business_date},
            ).scalar_one()
        ) or Decimal("0")
        if sem_source is None:
            reserved_sem = reserve_unallocated_sem_lines(
                self.session,
                source_account_ref=self.source_account_ref,
                business_date=self.business_date,
            )
        else:
            assert_sem_bookings(
                self.session, self.source_account_ref, self.business_date, sem_source
            )
            reserved_sem = persist_sem_reserves(
                self.session, self.source_account_ref, self.business_date, sem_source
            )
            if booked_sem + reserved_sem != expected_sem:
                raise DataPagesMartInvariantError(
                    "DATA_PAGES_SEM_SPEND_UNATTRIBUTED", business_date=self.business_date
                )
        if expected_sem.quantize(Decimal("0.01")) != (booked_sem + reserved_sem).quantize(
            Decimal("0.01")
        ):
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_SPEND_UNATTRIBUTED",
                business_date=self.business_date,
            )
        verify(*scope, previous, protected_rates)
        return _row_count(
            self.session,
            "mart_daily_sales_item_day",
            self.source_account_ref,
            self.business_date,
        )

    def _cost_rows(
        self,
        mart_rows,
        costs,
        protected_rates,
        now,
        actual_wfs_map,
        sample_state_map,
        history_7d_complete,
        history_30d_complete,
        rolling_map,
        trend_map,
        scoped=False,
        prior_charges=None,
        pending_ads=None,
    ):
        mart_rows = list(mart_rows)
        order_prices = release_policy.ACTUAL_WFS_SALES_DATE_RELEASED
        evidence = (
            lp.load_day(self.session, self.source_account_ref, self.business_date, mart_rows)
            if release_policy.use_order_prices()
            else {}
        )
        for row in mart_rows:
            cost_quantity = _decimal(row["cost_quantity"]) or Decimal("0")
            sales = _decimal(row["sales_amount"]) or Decimal("0")
            sales_qty = _decimal(row["sales_qty"]) or Decimal("0")
            return_qty = _decimal(row["return_qty"]) or Decimal("0")
            ad_spend = _decimal(row["ad_spend_amount"]) or Decimal("0")
            sem_ad_spend = _decimal(row["sem_ad_spend_amount"]) or Decimal("0")
            commission_rate = _decimal(row["commission_rate"]) or Decimal("0")
            gross_qty = _decimal(row["gross_sales_qty"]) or Decimal("0")
            gross_orders = _decimal(row["gross_order_count"]) or Decimal("0")
            gross_sales = _decimal(row["gross_sales_amount"]) or Decimal("0")
            sample_orders = _decimal(row["sample_order_count"]) or Decimal("0")
            sample_qty = _decimal(row["sample_qty"]) or Decimal("0")
            sample_amount = _decimal(row["sample_amount"]) or Decimal("0")
            refund_amount = _estimated_refund_sales_amount(sales, sales_qty, return_qty)
            net_commission = (
                _net_commission_after_refund(sales, refund_amount, commission_rate)
                if refund_amount is not None
                else None
            )

            sku_key = normalize_sku_key(row["local_sku"])
            cost = costs.get(sku_key) if sku_key is not None else None
            missing: list[str] = []
            warnings: list[str] = []
            sample_state = sample_state_map.get(
                (str(row["store_id"]), str(row["item_id"]), str(row["msku"]))
            )
            if sample_state is None or sample_state[0] == 0:
                warnings.append("sample_data_not_observed")
            elif sample_state[1] > 0:
                warnings.append("sample_verification_pending")
            if sample_orders > gross_orders:
                warnings.append("sample_order_count_exceeds_gross_order_count")
            if sample_qty > gross_qty:
                warnings.append("sample_qty_exceeds_gross_sales_qty")
            if sample_amount > gross_sales:
                warnings.append("sample_amount_exceeds_gross_sales_amount")
            sample_disputed = sample_qty > gross_qty or sample_amount > gross_sales
            evidence_disputed = SAMPLE_CONFLICT_WARNING in (row["calculation_warnings_json"] or [])
            if evidence_disputed:
                missing.append(SAMPLE_CONFLICT_WARNING)
                warnings.append(SAMPLE_CONFLICT_WARNING)
                refund_amount = None
                net_commission = None
            if sample_disputed:
                # Disputed sample evidence must not reduce SaleStat quantities or amounts,
                # nor produce a fabricated refund or commission estimate for this SKU-day.
                refund_amount = None
                net_commission = None
                missing.append("sample_exceeds_salestat_pending_review")
                warnings.append("sample_exceeds_salestat_pending_review")
                if not scoped:
                    record_sample_dispute(
                        self.session,
                        source_account_ref=self.source_account_ref,
                        business_date=self.business_date,
                        store_id=str(row["store_id"]),
                        item_id=str(row["item_id"]),
                        msku=str(row["msku"]),
                        sample_qty=sample_qty,
                        sales_qty=gross_qty,
                        sample_amount=sample_amount,
                        sales_amount=gross_sales,
                    )
            sample_disputed = sample_disputed or evidence_disputed
            paid_sales = (
                gross_sales if sample_disputed else max(gross_sales - sample_amount, Decimal("0"))
            )
            if refund_amount is None:
                missing.append("refund_amount_missing")
                warnings.append("refund_amount_missing")
            elif refund_amount > paid_sales:
                warnings.append("refund_amount_exceeds_paid_sales_amount")

            purchase_total = first_leg_total = wfs_expected_total = storage_total = None
            if cost is None:
                missing.append("product_management_sku_unmatched")
                warnings.append("product_management_sku_unmatched")
            else:
                purchase_total, first_leg_total, wfs_expected_total, storage_total = _cost_totals(
                    cost, cost_quantity
                )
                if cost.purchase_cost_unit_cny is None:
                    missing.append("purchase_cost_missing")
                if cost.first_leg_cost_unit_cny is None:
                    missing.append("first_leg_cost_missing")
                if cost.storage_fee_unit_usd is None:
                    missing.append("storage_fee_missing")
                if (
                    cost.purchase_cost_unit_cny is not None
                    or cost.first_leg_cost_unit_cny is not None
                ) and (cost.exchange_rate is None or cost.exchange_rate <= 0):
                    missing.append("fx_rate_missing")
            warnings.extend(code for code in missing if code not in warnings)
            if not history_7d_complete:
                warnings.append("sales_history_7d_incomplete")
            if not history_30d_complete:
                warnings.append("sales_history_30d_incomplete")

            identity = (str(row["store_id"]), str(row["item_id"]), str(row["msku"]))
            protected_base = protected_rates.get((identity[0], identity[1], identity[2].strip()))
            k = lp.key(row)
            exempt = confirmed_nonstandard(protected_rates, k)
            standard = False if exempt else getattr(cost, "standard_item", None)
            if k in getattr(protected_rates, "eligibility", {}):
                standard = protected_rates.eligibility[k]
            old = row if scoped else (prior_charges or {}).get(k)
            if protected_base is not None and not release_policy.allow_wfs_period_write():
                # Freeze a previously published period, including the paid surcharge.
                low_price_surcharge = lp.booked_extra(row, old)
                proof = (old.get("source_lineage_json") or {}).get(lp.PROOF) or {
                    "state": "retained",
                    "covered": "0",
                    "units": str(int(low_price_surcharge)),
                }
            elif order_prices:
                low_price_surcharge, proof = lp.decide(
                    row, evidence.get(k), standard, old, sample_disputed or lp.disputed_sale(row)
                )
            elif release_policy.allow_wfs_period_write():
                low_price_surcharge, proof = lp.operating(
                    row, standard, old, sample_disputed, evidence.get(k)
                )
            else:
                low_price_surcharge = _low_price_delivery_surcharge(sales, sales_qty)
                proof = None
            if proof and proof["state"] in ("retained", "partial"):
                missing.append(lp.PENDING)
                warnings.append(lp.PENDING)
            if protected_base is not None and release_policy.allow_wfs_period_write():
                from app.modules.warehouse_wfs.rate_replay import refine_row

                protected_base = refine_row(
                    protected_rates,
                    row,
                    lp.audit_extra(proof, low_price_surcharge),
                    sample_disputed,
                )
            if protected_base is not None:
                # Apply once, before gross profit, ROI, margin and the SKU rollup.
                # Do not manufacture settled coverage or update the standard.
                wfs_expected_unit = cost.wfs_fee_unit_usd if cost is not None else None
                wfs_unit, wfs_total = protected_cost(
                    protected_base, cost_quantity, low_price_surcharge
                )
                wfs_source = "wfs_anomaly_period"
                wfs_actual_total = wfs_variance = wfs_variance_rate = None
            elif ACTUAL_WFS_SALES_DATE_RELEASED:
                wfs_expected_unit = cost.wfs_fee_unit_usd if cost is not None else None

                effective_wfs = compose_wfs_cost(
                    cost_quantity=cost_quantity,
                    paid_quantity=sales_qty,
                    expected_unit_usd=wfs_expected_unit,
                    reference_surcharge=low_price_surcharge,
                    actual=actual_wfs_map.get(identity),
                    sample_disputed=sample_disputed,
                )

                wfs_actual_total = effective_wfs.actual_usd
                wfs_total = effective_wfs.total_usd
                wfs_variance = effective_wfs.variance_usd
                wfs_variance_rate = effective_wfs.variance_rate
                wfs_source = effective_wfs.source

                wfs_unit = (
                    wfs_total / cost_quantity
                    if wfs_total is not None and cost_quantity > 0
                    else wfs_expected_unit
                )

                if wfs_total is None:
                    missing.append("wfs_fee_missing")

                warnings.extend(code for code in effective_wfs.warnings if code not in warnings)
                warnings.extend(code for code in missing if code not in warnings)
            else:
                wfs_actual_total = actual_wfs_map.get(identity)
                wfs_total = (
                    wfs_actual_total
                    if wfs_actual_total is not None
                    else wfs_expected_total + low_price_surcharge
                    if wfs_expected_total is not None
                    else None
                )
                wfs_unit = (
                    wfs_total / cost_quantity
                    if wfs_total is not None and cost_quantity > 0
                    else (cost.wfs_fee_unit_usd if cost is not None else None)
                )
                wfs_variance = (
                    wfs_actual_total - wfs_expected_total
                    if wfs_actual_total is not None and wfs_expected_total is not None
                    else None
                )
                wfs_variance_rate = (
                    wfs_variance / wfs_expected_total
                    if wfs_variance is not None
                    and wfs_expected_total is not None
                    and wfs_expected_total > 0
                    else None
                )
                wfs_source = (
                    "walmart_statement" if wfs_actual_total is not None else "product_management"
                )
                if wfs_actual_total is not None and wfs_expected_total is None:
                    warnings.append("wfs_actual_without_expected_fee")
                elif wfs_variance is not None and wfs_variance > low_price_surcharge:
                    warnings.append("wfs_overcharge_detected")
                wfs_expected_unit = cost.wfs_fee_unit_usd if cost is not None else None

            # Do not make another store pay for a missing SKU. Cost-only
            # recalculations must also retain the pending marker until a fresh day.
            if pending_ads is None:
                ad_pending = "ad_allocation_pending" in (row.get("missing_cost_codes_json") or [])
            else:
                sid, iid = row["store_id"], row["item_id"]
                ad_pending = any(
                    k in pending_ads for k in ((sid, iid), (None, iid), (sid, None), (None, None))
                )
            if ad_pending:
                missing.append("ad_allocation_pending")
                warnings.append("ad_allocation_pending")
            complete_costs = all(
                value is not None
                for value in (purchase_total, first_leg_total, wfs_total, storage_total)
            )
            if not missing and complete_costs:
                cost_status = "complete"
            elif cost is not None or refund_amount is None:
                cost_status = "partial"
            else:
                cost_status = "missing"

            # An over-counted sample cannot yield a trustworthy paid-sales profit.
            # Publish other SKUs, while leaving this SKU's profit explicitly unknown.
            gross_profit = (
                sales
                - ad_spend
                - sem_ad_spend
                - (refund_amount or Decimal("0"))
                - (net_commission or Decimal("0"))
                - purchase_total
                - first_leg_total
                - wfs_total
                - storage_total
                if not sample_disputed
                and not ad_pending
                and complete_costs
                and refund_amount is not None
                and net_commission is not None
                and purchase_total is not None
                and first_leg_total is not None
                and wfs_total is not None
                and storage_total is not None
                else None
            )
            gross_margin = gross_profit / sales if gross_profit is not None and sales > 0 else None
            roi_denominator = (
                purchase_total + first_leg_total
                if purchase_total is not None and first_leg_total is not None
                else None
            )
            roi = (
                gross_profit / roi_denominator
                if gross_profit is not None and roi_denominator is not None and roi_denominator > 0
                else None
            )
            rolling_return, rolling_sales = rolling_map.get(identity, (Decimal("0"), Decimal("0")))
            return_rate_30d = (
                rolling_return / rolling_sales
                if history_30d_complete and rolling_sales > 0
                else None
            )
            trend = (
                [
                    {
                        "date": (self.business_date - timedelta(days=offset)).isoformat(),
                        "sales_qty": str(
                            trend_map.get(
                                (
                                    str(row["store_id"]),
                                    str(row["item_id"]),
                                    str(row["msku"]),
                                    self.business_date - timedelta(days=offset),
                                ),
                                Decimal("0"),
                            )
                        ),
                    }
                    for offset in range(7, 0, -1)
                ]
                if history_7d_complete
                else []
            )
            if scoped:
                trend = row["sales_7d_trend_json"]
                return_rate_30d = row["return_rate_30d"]
                warnings = list(
                    dict.fromkeys(
                        [
                            *(
                                x
                                for x in row["calculation_warnings_json"] or []
                                if x != lp.PENDING
                                and x not in (row["missing_cost_codes_json"] or [])
                            ),
                            *(x for x in warnings if x != "sample_data_not_observed"),
                        ]
                    )
                )
            yield (
                text(
                    "update mart_daily_sales_item_day set owner_ref=:owner_ref,return_rate_30d=:return_rate_30d,"
                    "refund_amount=:refund_amount,refund_currency_code='USD',"
                    "wfs_fee_unit_amount=:wfs_unit,wfs_fee_total_amount=:wfs_total,"
                    "wfs_low_price_surcharge_amount=:wfs_low_price_surcharge,wfs_fee_currency_code='USD',"
                    "wfs_fee_expected_unit_amount=:wfs_expected_unit,wfs_fee_expected_total_amount=:wfs_expected_total,"
                    "wfs_fee_actual_total_amount=:wfs_actual_total,wfs_fee_variance_amount=:wfs_variance,"
                    "wfs_fee_variance_rate=:wfs_variance_rate,wfs_fee_source=:wfs_source,"
                    "purchase_cost_unit_cny=:purchase_unit,purchase_cost_total_usd=:purchase_total,"
                    "purchase_cost_estimated_total_usd=:purchase_total,purchase_cost_actual_total_usd=null,"
                    "purchase_cost_source=:purchase_source,"
                    "first_leg_cost_unit_cny=:first_leg_unit,first_leg_cost_total_usd=:first_leg_total,"
                    "first_leg_cost_estimated_total_usd=:first_leg_total,first_leg_cost_actual_total_usd=null,"
                    "first_leg_cost_source=:first_leg_source,"
                    "storage_fee_unit_amount=:storage_unit,storage_fee_total_amount=:storage_total,"
                    "storage_fee_estimated_total_amount=:storage_total,storage_fee_actual_total_amount=null,"
                    "storage_fee_source=:storage_source,storage_fee_currency_code='USD',"
                    "exchange_rate=:exchange_rate,fx_date=:fx_date,fx_source=:fx_source,"
                    "commission_fee_amount=:commission,"
                    "gross_profit_amount=:gross_profit,gross_profit_currency_code='USD',gross_margin=:gross_margin,"
                    "roi=:roi,cost_status=:cost_status,missing_cost_codes_json=cast(:missing_codes as jsonb),"
                    "calculation_warnings_json=cast(:warnings as jsonb),"
                    "source_lineage_json=coalesce(source_lineage_json,'{}'::jsonb)"
                    "||cast(:wfs_lineage as jsonb),"
                    "sales_7d_trend_json=cast(:trend as jsonb),calc_version=:runner,updated_at=:now where id=:id"
                ),
                {
                    "id": str(row["id"]),
                    "owner_ref": cost.owner_ref if cost is not None else None,
                    "return_rate_30d": return_rate_30d,
                    "refund_amount": refund_amount,
                    "wfs_unit": wfs_unit,
                    "wfs_total": wfs_total,
                    "wfs_low_price_surcharge": low_price_surcharge,
                    "wfs_expected_unit": wfs_expected_unit,
                    "wfs_expected_total": wfs_expected_total,
                    "wfs_actual_total": wfs_actual_total,
                    "wfs_variance": wfs_variance,
                    "wfs_variance_rate": wfs_variance_rate,
                    "wfs_source": wfs_source,
                    "wfs_lineage": (
                        _json(
                            {
                                lp.PROOF: proof,
                                "wfs_cost_basis": wfs_source,
                                "wfs_protected_base_usd": str(protected_base),
                                "wfs_period_nonstandard": exempt,
                            }
                        )
                        if protected_base is not None
                        else _json(
                            {
                                lp.PROOF: proof,
                                "wfs_actual_covered_quantity": str(effective_wfs.covered_quantity),
                                "wfs_estimated_surcharge_usd": str(
                                    effective_wfs.estimated_surcharge_usd
                                ),
                                "wfs_reference_surcharge_usd": str(low_price_surcharge),
                                "wfs_cost_basis": wfs_source,
                            }
                        )
                        if ACTUAL_WFS_SALES_DATE_RELEASED
                        else _json({lp.PROOF: proof})
                    ),
                    "purchase_unit": cost.purchase_cost_unit_cny if cost is not None else None,
                    "purchase_total": purchase_total,
                    "purchase_source": "product_management" if cost is not None else None,
                    "first_leg_unit": cost.first_leg_cost_unit_cny if cost is not None else None,
                    "first_leg_total": first_leg_total,
                    "first_leg_source": "product_management" if cost is not None else None,
                    "storage_unit": cost.storage_fee_unit_usd if cost is not None else None,
                    "storage_total": storage_total,
                    "storage_source": "product_management" if cost is not None else None,
                    "exchange_rate": cost.exchange_rate if cost is not None else None,
                    "fx_date": cost.fx_date if cost is not None else None,
                    "fx_source": cost.fx_source if cost is not None else "lingxing_my_rate_missing",
                    "commission": net_commission,
                    "gross_profit": gross_profit,
                    "gross_margin": gross_margin,
                    "roi": roi,
                    "cost_status": cost_status,
                    "missing_codes": _json(missing),
                    "warnings": _json(warnings),
                    "trend": _json(trend),
                    "runner": DAILY_SALES_V2_VERSION,
                    "now": now,
                },
            )

    def _refresh_order_profit_mart(self) -> int:
        """Keep the persisted SKU-day rollup aligned with the Daily Sales truth."""
        from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

        lock_sem_mart(self.session, self.source_account_ref, self.business_date)
        now = _now()
        self.session.execute(
            text(
                "delete from mart_order_profit_sku_day where source_account_ref=:account and business_date_la=:day"
            ),
            {"account": self.source_account_ref, "day": self.business_date},
        )
        self.session.execute(
            text(
                "insert into mart_order_profit_sku_day "
                "(id,business_date_la,source_account_ref,local_sku,item_ids_json,store_ids_json,store_count,item_count,"
                "sales_qty,order_count,sales_amount,sales_currency_code,return_qty,refund_amount,"
                "refund_loss_amount,ad_spend_amount,sem_ad_spend_amount,"
                "commission_fee_amount,wfs_fee_total_amount,wfs_low_price_surcharge_amount,"
                "purchase_cost_total_usd,first_leg_cost_total_usd,"
                "storage_fee_total_amount,gross_profit_amount,gross_profit_currency_code,gross_margin,roi,cost_status,"
                "missing_cost_codes_json,source_lineage_json,calc_version,calculated_at,created_at,updated_at) "
                "select gen_random_uuid(),business_date_la,source_account_ref,coalesce(nullif(local_sku,''),item_id),"
                "jsonb_agg(distinct item_id order by item_id),"
                "jsonb_agg(distinct store_id order by store_id),"
                "count(distinct store_id),count(distinct item_id),"
                "sum(coalesce(sales_qty,0)),sum(coalesce(order_count,0)),sum(coalesce(sales_amount,0)),"
                "coalesce(max(sales_currency_code),'USD'),sum(coalesce(return_qty,0)),"
                "sum(coalesce(refund_amount,0)),"
                "sum(coalesce(refund_amount,0) * (1 - coalesce(commission_rate,0))),"
                "sum(coalesce(ad_spend_amount,0)),sum(coalesce(sem_ad_spend_amount,0)),"
                "sum(coalesce(commission_fee_amount,0)),sum(coalesce(wfs_fee_total_amount,0)),"
                "sum(coalesce(wfs_low_price_surcharge_amount,0)),"
                "sum(coalesce(purchase_cost_total_usd,0)),sum(coalesce(first_leg_cost_total_usd,0)),"
                "sum(coalesce(storage_fee_total_amount,0)),"
                "case when bool_and(gross_profit_amount is not null) then sum(gross_profit_amount) end,'USD',"
                "case when bool_and(gross_profit_amount is not null) and sum(sales_amount)>0 "
                "then sum(gross_profit_amount)/sum(sales_amount) end,"
                "case when bool_and(gross_profit_amount is not null) "
                "and sum(coalesce(purchase_cost_total_usd,0)+coalesce(first_leg_cost_total_usd,0))>0 "
                "then sum(gross_profit_amount)/"
                "sum(coalesce(purchase_cost_total_usd,0)+coalesce(first_leg_cost_total_usd,0)) end,"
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
                "runner": DAILY_SALES_V2_VERSION,
                "now": now,
            },
        )
        assert_sem_profit_rollup(self.session, self.source_account_ref, self.business_date)
        return _row_count(
            self.session,
            "mart_order_profit_sku_day",
            self.source_account_ref,
            self.business_date,
        )


def _text_or_none(value: object) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _json(value: object) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
