"""Read-only WFS actual cost resolution by sales business date."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.warehouse_wfs.models import WfsSettlementCollection
from app.modules.warehouse_wfs.settlement_repository import (
    WfsSettlementPersistenceError,
    WfsSettlementRepository,
)


@dataclass(frozen=True)
class ActualWfsCoverage:
    amount_usd: Decimal
    quantity: Decimal
    order_count: int


def resolve_actual_sales_costs(
    candidates: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str, str], ActualWfsCoverage]:
    """Adopt only the latest complete observation after checking all copies."""
    grouped = defaultdict(list)

    for row in candidates:
        key = (
            row["store_id"],
            row["platform_order_no"],
            row["msku"],
        )
        grouped[key].append(row)

    result = {}

    for rows in grouped.values():
        signatures = {
            (
                row["item_id"],
                row["actual_fee"],
                row["sales_num"],
                row["order_quantity"],
                row["settlement_date"],
                row["currency_code"],
            )
            for row in rows
        }

        if len(signatures) != 1:
            continue

        # All snapshots, including superseded/unverified ones, are witnesses
        # to conflicting identities or amounts. Never add overlapping copies.
        if any(row["collection_id"] is None for row in rows):
            continue
        if len({row["collection_id"] for row in rows}) != len(rows):
            continue
        latest = [row for row in rows if row["is_latest"]]
        if len(latest) != 1 or not latest[0]["eligible"]:
            continue
        row = latest[0]
        if row["item_id"] != row["order_item_id"] or row["settlement_date"] is None:
            continue
        amount = row["actual_fee"]
        quantity = row["sales_num"]

        if (
            amount is None
            or quantity is None
            or amount < 0
            or quantity <= 0
            or quantity != row["order_quantity"]
            or row["currency_code"] != "USD"
        ):
            continue

        key = (
            row["store_id"],
            row["item_id"],
            row["msku"],
        )

        previous = result.get(
            key,
            ActualWfsCoverage(Decimal("0"), Decimal("0"), 0),
        )

        result[key] = ActualWfsCoverage(
            amount_usd=previous.amount_usd + amount,
            quantity=previous.quantity + quantity,
            order_count=previous.order_count + 1,
        )

    return result


CANDIDATE_SQL = """
WITH target_keys AS (
    SELECT DISTINCT
        store_id,
        platform_order_no,
        trim(msku) AS msku
    FROM fact_walmart_order_items
    WHERE source_account_ref = :account
      AND business_date_la = :day
      AND is_identity_current = true
      AND nullif(trim(platform_order_no), '') IS NOT NULL
      AND nullif(trim(msku), '') IS NOT NULL
),
order_scope AS (
    SELECT
        o.store_id,
        o.platform_order_no,
        trim(o.msku) AS msku,
        min(o.item_id) AS item_id,
        sum(o.quantity) AS order_quantity
    FROM fact_walmart_order_items o
    JOIN target_keys k
      ON k.store_id = o.store_id
     AND k.platform_order_no = o.platform_order_no
     AND k.msku = trim(o.msku)
    WHERE o.source_account_ref = :account
      AND o.is_identity_current = true
    GROUP BY o.store_id, o.platform_order_no, trim(o.msku)
    HAVING count(distinct o.business_date_la) = 1
       AND count(o.business_date_la) = count(*)
       AND min(o.business_date_la) = :day
       AND count(distinct o.source_order_id) = 1
       AND count(nullif(trim(o.source_order_id), '')) = count(*)
       AND count(distinct o.item_id) = 1
       AND count(o.item_id) = count(*)
       AND count(o.quantity) = count(*)
       AND min(o.quantity) > 0
)
SELECT
    f.store_id,
    f.item_id,
    trim(f.msku) AS msku,
    f.platform_order_no,
    f.actual_fee_amount AS actual_fee,
    f.sales_num,
    f.settlement_date,
    f.currency_code,
    f.collection_id,
    o.item_id AS order_item_id,
    o.order_quantity,
    coalesce(latest.id = f.collection_id, false) AS is_latest
FROM fact_walmart_wfs_fee_actual f
JOIN order_scope o
  ON o.store_id = f.store_id
 AND o.platform_order_no = f.platform_order_no
 AND o.msku = trim(f.msku)
LEFT JOIN LATERAL (
    SELECT c.id
    FROM gov_wfs_settlement_collections c
    WHERE c.source_account_ref = f.source_account_ref
      AND c.store_id = f.store_id
      AND c.window_start <= f.settlement_date
      AND c.window_end >= f.settlement_date
      AND c.collection_status IN ('verified', 'partial')
      AND c.finished_at IS NOT NULL
    ORDER BY c.finished_at DESC, c.created_at DESC, c.id DESC
    LIMIT 1
) latest ON true
WHERE f.source_account_ref = :account
  AND f.source_type = 'lingxing_profit_order_v2'
"""


COLLECTION_COUNTS_SQL = """
SELECT count(*) AS total,
       count(*) FILTER (
           WHERE source_account_ref = :account
             AND store_id = :store
             AND source_type = 'lingxing_profit_order_v2'
             AND currency_code = 'USD'
             AND settlement_date BETWEEN :start AND :end
       ) AS scoped
FROM fact_walmart_wfs_fee_actual
WHERE collection_id = :collection_id
"""


def collection_counts_valid(collection: WfsSettlementCollection, total: int, scoped: int) -> bool:
    """Completeness is proved by persisted rows as well as manifest counters."""
    return bool(
        collection.finished_at is not None
        and collection.collection_status in {"verified", "partial"}
        and collection.wfs_scope_status == "verified_wfs"
        and collection.expected_total is not None
        and collection.expected_total == collection.captured_count
        and collection.verified_count == collection.accepted_count == total == scoped
        and collection.accepted_count
        + collection.business_excluded_count
        + collection.invalid_count
        == collection.captured_count
        and not collection.missing_store_count
        and not collection.duplicate_count
        and not collection.missing_identity_count
        and (collection.collection_status != "verified" or not collection.invalid_count)
    )


def load_actual_sales_costs(
    session: Session,
    *,
    source_account_ref: str,
    business_date: date,
) -> dict[tuple[str, str, str], ActualWfsCoverage]:
    rows = (
        session.execute(
            text(CANDIDATE_SQL),
            {"account": source_account_ref, "day": business_date},
        )
        .mappings()
        .all()
    )

    repository = WfsSettlementRepository(session)
    collection_evidence = {}
    candidates = []

    for raw in rows:
        row = dict(raw)
        collection_id = row["collection_id"]

        # Older copies must participate in conflict detection but must not
        # qualify as a publication source, even when a newer run is incomplete.
        row["eligible"] = False
        if not row["is_latest"]:
            candidates.append(row)
            continue

        if collection_id not in collection_evidence:
            collection = session.get(WfsSettlementCollection, collection_id)
            eligible = False
            isolated = frozenset()

            if (
                collection is not None
                and collection.source_account_ref == source_account_ref
                and collection.store_id == row["store_id"]
            ):
                counts = (
                    session.execute(
                        text(COLLECTION_COUNTS_SQL),
                        {
                            "collection_id": collection_id,
                            "account": source_account_ref,
                            "store": collection.store_id,
                            "start": collection.window_start,
                            "end": collection.window_end,
                        },
                    )
                    .mappings()
                    .one()
                )
                if collection_counts_valid(collection, counts["total"], counts["scoped"]):
                    try:
                        isolated = repository.isolated_skus(collection)
                        eligible = True
                    except WfsSettlementPersistenceError:
                        eligible = False

            collection_evidence[collection_id] = (eligible, isolated)

        eligible, isolated = collection_evidence[collection_id]
        row["eligible"] = eligible and row["msku"] not in isolated
        candidates.append(row)

    return resolve_actual_sales_costs(candidates)


@dataclass(frozen=True)
class EffectiveWfsCost:
    total_usd: Decimal | None
    actual_usd: Decimal | None
    covered_quantity: Decimal
    variance_usd: Decimal | None
    variance_rate: Decimal | None
    estimated_surcharge_usd: Decimal
    source: str
    warnings: tuple[str, ...]


def compose_wfs_cost(
    *,
    cost_quantity: Decimal,
    paid_quantity: Decimal,
    expected_unit_usd: Decimal | None,
    reference_surcharge: Decimal,
    actual: ActualWfsCoverage | None,
    sample_disputed: bool = False,
) -> EffectiveWfsCost:
    """Use verified actual costs only for their covered units."""
    zero = Decimal("0")
    warnings: list[str] = []

    expected_base = expected_unit_usd * cost_quantity if expected_unit_usd is not None else None

    def estimate_only() -> EffectiveWfsCost:
        return EffectiveWfsCost(
            total_usd=(expected_base + reference_surcharge if expected_base is not None else None),
            actual_usd=None,
            covered_quantity=zero,
            variance_usd=None,
            variance_rate=None,
            estimated_surcharge_usd=reference_surcharge,
            source="product_management",
            warnings=tuple(warnings),
        )

    if actual is None:
        return estimate_only()

    if (
        sample_disputed
        or actual.quantity <= zero
        or actual.quantity > cost_quantity
        or actual.amount_usd < zero
        or actual.order_count <= 0
    ):
        warnings.append("wfs_actual_coverage_invalid")
        return estimate_only()

    remaining = cost_quantity - actual.quantity

    # Mixed sample/paid quantities cannot be allocated an exact
    # paid-unit surcharge without additional order-level evidence.
    if remaining > zero and reference_surcharge > zero and paid_quantity != cost_quantity:
        warnings.append("wfs_actual_sample_surcharge_unresolved")
        return estimate_only()

    estimated_surcharge = reference_surcharge * remaining / cost_quantity

    covered_surcharge = reference_surcharge - estimated_surcharge

    covered_expected = (
        expected_unit_usd * actual.quantity + covered_surcharge
        if expected_unit_usd is not None
        else None
    )

    variance = actual.amount_usd - covered_expected if covered_expected is not None else None

    variance_rate = (
        variance / covered_expected
        if variance is not None and covered_expected is not None and covered_expected > zero
        else None
    )

    if covered_expected is None:
        warnings.append("wfs_actual_without_expected_fee")
    elif variance is not None and variance > zero:
        warnings.append("wfs_overcharge_detected")

    if remaining == zero:
        total = actual.amount_usd
        source = "walmart_statement"
    elif expected_unit_usd is None:
        total = None
        source = "actual_plus_estimate"
        warnings.append("wfs_uncovered_estimate_missing")
    else:
        total = actual.amount_usd + expected_unit_usd * remaining + estimated_surcharge
        source = "actual_plus_estimate"

    return EffectiveWfsCost(
        total_usd=total,
        actual_usd=actual.amount_usd,
        covered_quantity=actual.quantity,
        variance_usd=variance,
        variance_rate=variance_rate,
        estimated_surcharge_usd=estimated_surcharge,
        source=source,
        warnings=tuple(warnings),
    )
