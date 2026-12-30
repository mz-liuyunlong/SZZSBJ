"""Pure WFS anomaly candidate detection. No database writes."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from app.modules.product_management.calculations import (
    WFS_LOW_PRICE_RULE_VERSION,
    WFS_LOW_PRICE_SURCHARGE_USD,
    wfs_low_price_surcharge_usd,
)
from app.modules.warehouse_wfs.fee_detection import (
    MIN_SAMPLE_UNITS,
    ResolvedWfsFee,
    calculate_wfs_amounts,
    is_wfs_overcharge,
)

MONEY = Decimal("0.01")
REVIEW_FLOOR = "wfs_excess_floor_v1:"


@dataclass(frozen=True)
class WfsStandardFee:
    source_account_ref: str
    store_id: str
    msku: str
    unit_fee: Decimal
    source: str
    rule_version: str
    calculation_status: str = "ok"
    calculated_at: datetime | None = None
    historical_applicability: str = "current_only"
    # None is reserved for old callers without a price-aware standard.
    low_price_surcharge_applicable: bool | None = None


@dataclass(frozen=True)
class WfsSalesEvidence:
    historical_units: Decimal | None
    sales_start_date: date | None
    sales_end_date: date | None
    coverage_status: str
    coverage_start_date: date | None = None
    coverage_end_date: date | None = None
    coverage_reason: str = "unproven"
    source_watermark: str | None = None


@dataclass(frozen=True)
class WfsAnomalyCandidate:
    source_account_ref: str
    store_id: str
    msku: str
    actual_unit_fee: Decimal
    standard_unit_fee: Decimal
    unit_overcharge: Decimal
    sample_units: Decimal
    sample_orders: int
    estimated_sample_overcharge: Decimal
    standard_source: str
    rule_version: str
    mode_count: int = 0
    historical_units: Decimal | None = None
    sales_start_date: date | None = None
    sales_end_date: date | None = None
    legacy_estimated_overcharge: Decimal | None = None
    theoretical_overcharge: Decimal = Decimal("0")
    net_sample_difference: Decimal = Decimal("0")
    latest_settlement_date: date | None = None
    evidence_status: str = "REVIEW_REQUIRED"
    case_eligible: bool = False
    sales_coverage_status: str = "unknown"
    sales_coverage_reason: str = "unproven"
    sales_coverage_start_date: date | None = None
    sales_coverage_end_date: date | None = None
    sales_source_watermark: str | None = None
    fee_scope_status: str = "unverified"
    evidence_age_days: int | None = None


@dataclass(frozen=True)
class WfsDetectionSummary:
    scanned: int
    anomalies: int
    missing_standard: int
    insufficient_samples: int
    normal: int
    candidates: tuple[WfsAnomalyCandidate, ...]
    unresolved_price: int = 0
    normal_evidence: tuple[WfsAnomalyCandidate, ...] = ()
    additional_reviews: tuple[WfsAnomalyCandidate, ...] = ()


def _review_floor(
    actual: ResolvedWfsFee, standard: WfsStandardFee, today: date, max_age: int
) -> WfsAnomalyCandidate | None:
    """A bound can flag an overcharge, never establish an exact base or recovery."""
    if actual.fee_scope_status != "verified_wfs" or standard.low_price_surcharge_applicable is None:
        return None
    ceiling = standard.unit_fee + WFS_LOW_PRICE_SURCHARGE_USD
    hits = []
    for sample in actual.order_samples:
        qty = sample.sales_units
        if not qty.is_finite() or qty <= 0 or qty % 1 or not sample.platform_order_no.strip():
            continue
        if not sample.unit_fee.is_finite() or not is_wfs_overcharge(
            actual_unit_fee=sample.unit_fee, standard_unit_fee=ceiling
        ):
            continue
        total = sample.settled_amount
        if total is None:
            total = sample.unit_fee * qty
        if total.is_finite() and total > ceiling * qty:
            hits.append((sample, total - ceiling * qty))
    if not hits:
        return None
    latest = max(x.settlement_date for x, _ in hits)
    age = (today - latest).days
    counts = Counter(x.unit_fee for x, _ in hits)
    fee = max(counts, key=lambda f: (counts[f], f))
    floor = sum((excess for _, excess in hits), Decimal(0)).quantize(MONEY, rounding=ROUND_DOWN)
    if not floor:
        return None
    return WfsAnomalyCandidate(
        source_account_ref=actual.source_account_ref,
        store_id=actual.store_id,
        msku=actual.msku,
        actual_unit_fee=fee,
        standard_unit_fee=ceiling,
        unit_overcharge=fee - ceiling,
        sample_units=sum((x.sales_units for x, _ in hits), Decimal(0)),
        sample_orders=len(hits),
        mode_count=counts[fee],
        estimated_sample_overcharge=floor,
        theoretical_overcharge=floor,
        net_sample_difference=floor,
        latest_settlement_date=latest,
        evidence_age_days=age,
        evidence_status="FUTURE_EVIDENCE"
        if age < 0
        else "STALE"
        if age > max_age
        else "REVIEW_REQUIRED",
        case_eligible=False,
        standard_source=standard.source,
        rule_version=REVIEW_FLOOR + standard.rule_version[:40],
        fee_scope_status=actual.fee_scope_status,
    )


def detect_wfs_anomalies(
    actual_fees: list[ResolvedWfsFee],
    standard_fees: list[WfsStandardFee],
    sales_evidence: dict[tuple[str, str, str], WfsSalesEvidence] | None = None,
    *,
    as_of: date | None = None,
    max_stale_days: int = 14,
    min_sample_units: int = MIN_SAMPLE_UNITS,
) -> WfsDetectionSummary:
    """Compare resolved actual rates with exact account/store/MSKU standards.

    The three monetary metrics are deliberately separate. Current Product
    Management fees applied to historical orders are estimates, not claim amounts.
    """

    standard_by_key: dict[tuple[str, str, str], WfsStandardFee] = {}

    for standard_item in standard_fees:
        key = (
            standard_item.source_account_ref,
            standard_item.store_id,
            standard_item.msku,
        )
        if key in standard_by_key:
            raise ValueError("WFS_DUPLICATE_STANDARD_IDENTITY")
        if standard_item.unit_fee <= 0 or not standard_item.unit_fee.is_finite():
            raise ValueError("WFS_INVALID_STANDARD_FEE")
        standard_by_key[key] = standard_item

    seen_actual: set[tuple[str, str, str]] = set()
    candidates: list[WfsAnomalyCandidate] = []
    missing_standard = 0
    insufficient_samples = 0
    normal = 0
    unresolved_price = 0
    additional_reviews = []
    normal_evidence: list[WfsAnomalyCandidate] = []
    sales_evidence = sales_evidence or {}
    detection_date = as_of or datetime.now(UTC).date()

    for actual in actual_fees:
        key = (
            actual.source_account_ref,
            actual.store_id,
            actual.msku,
        )
        if key in seen_actual:
            raise ValueError("WFS_DUPLICATE_ACTUAL_IDENTITY")
        seen_actual.add(key)

        matched_standard = standard_by_key.get(key)
        if actual.unit_fee is None:
            insufficient_samples += 1
            if matched_standard and matched_standard.calculation_status == "ok":
                bound = _review_floor(actual, matched_standard, detection_date, max_stale_days)
                if bound:
                    candidates.append(bound)
                    unresolved_price += int(
                        any(x.retail_unit_price_usd is None for x in actual.order_samples)
                    )
            continue

        if matched_standard is None or matched_standard.calculation_status != "ok":
            missing_standard += 1
            continue

        sales = sales_evidence.get(key)
        historical_units = sales.historical_units if sales is not None else None
        actual_unit = actual.unit_fee
        standard_unit = matched_standard.unit_fee
        sample_units = actual.sample_units
        sample_orders = actual.fee_orders
        mode_count = actual.mode_count
        latest_date = actual.latest_settlement_date
        price_aware = matched_standard.low_price_surcharge_applicable is not None
        is_normal = False
        if price_aware:
            # Compare each settled order to its own legally applicable rate.
            # Mixing today's price or pooling low/high-price charges creates false positives.
            priced = []
            missing = False
            for sample in actual.order_samples:
                surcharge = wfs_low_price_surcharge_usd(
                    sample.retail_unit_price_usd,
                    standard_item=matched_standard.low_price_surcharge_applicable is True,
                )
                if (
                    surcharge is None
                    or sample.retail_unit_price_usd is None
                    or not sample.retail_unit_price_usd.is_finite()
                    or sample.retail_unit_price_usd <= 0
                ):
                    missing = True
                    continue
                expected = matched_standard.unit_fee + surcharge
                priced.append((sample, expected, sample.unit_fee - expected))
            sample_units = sum((sample.sales_units for sample, _, _ in priced), Decimal("0"))
            if missing or not priced:
                unresolved_price += 1
            if not priced or sample_units < min_sample_units:
                insufficient_samples += 1
                bound = _review_floor(actual, matched_standard, detection_date, max_stale_days)
                if bound:
                    candidates.append(bound)
                continue
            positive = [
                (sample, expected, difference)
                for sample, expected, difference in priced
                if is_wfs_overcharge(actual_unit_fee=sample.unit_fee, standard_unit_fee=expected)
            ]
            # Keep an actual charged/expected pair, rather than display an invented
            # average rate. Pick the most common positive excess, then latest.
            comparable = positive or priced
            counts = Counter((difference, expected) for _, expected, difference in comparable)
            selected_sample, standard_unit, raw_diff = max(
                comparable,
                key=lambda row: (
                    counts[(row[2], row[1])],
                    row[0].settlement_date,
                    row[2],
                    row[1],
                ),
            )
            actual_unit = selected_sample.unit_fee
            mode_count = counts[(raw_diff, standard_unit)]
            diff = max(raw_diff, Decimal("0"))
            sample_orders = len(priced)
            latest_date = max(sample.settlement_date for sample, _, _ in comparable)
            if any(sample.settlement_date > detection_date for sample, _, _ in priced):
                latest_date = max(sample.settlement_date for sample, _, _ in priced)
            theoretical = sum(
                (
                    max(difference, Decimal("0")) * sample.sales_units
                    for sample, _, difference in priced
                ),
                Decimal("0"),
            ).quantize(MONEY, rounding=ROUND_HALF_UP)
            net_difference = sum(
                (difference * sample.sales_units for sample, _, difference in priced),
                Decimal("0"),
            ).quantize(MONEY, rounding=ROUND_HALF_UP)
            # Extrapolate only when all comparable samples share a single excess.
            # Otherwise use the known order-level amount, not a lifetime guess.
            homogeneous = not missing and all(difference == diff for _, _, difference in priced)
            legacy_estimate = (
                (diff * historical_units).quantize(MONEY, rounding=ROUND_HALF_UP)
                if (
                    homogeneous
                    and historical_units is not None
                    and sales is not None
                    and sales.coverage_status == "complete"
                )
                else None
            )
            if positive and missing:
                # Only unpriced orders may contribute to this separate lower bound.
                unpriced = tuple(
                    x
                    for x in actual.order_samples
                    if x.retail_unit_price_usd is None
                    or not x.retail_unit_price_usd.is_finite()
                    or x.retail_unit_price_usd <= 0
                )
                bound = _review_floor(
                    replace(actual, order_samples=unpriced),
                    matched_standard,
                    detection_date,
                    max_stale_days,
                )
                if bound:
                    additional_reviews.append(bound)
            if not positive:
                if missing:
                    bound = _review_floor(actual, matched_standard, detection_date, max_stale_days)
                    if bound:
                        candidates.append(bound)
                    continue
                normal += 1
                is_normal = True
        else:
            if not is_wfs_overcharge(actual_unit_fee=actual_unit, standard_unit_fee=standard_unit):
                normal += 1
                continue
            diff = actual_unit - standard_unit
            if actual.order_samples:
                amounts = calculate_wfs_amounts(
                    actual.order_samples,
                    standard_unit_fee=standard_unit,
                    actual_unit_fee=actual_unit,
                    historical_units=historical_units,
                )
                legacy_estimate = amounts.legacy_estimate
                theoretical = amounts.theoretical_overcharge
                net_difference = amounts.net_sample_difference
            else:
                theoretical = (diff * sample_units).quantize(MONEY, rounding=ROUND_HALF_UP)
                net_difference = theoretical
                legacy_estimate = (
                    (diff * historical_units).quantize(MONEY, rounding=ROUND_HALF_UP)
                    if historical_units is not None
                    else None
                )
        evidence_age_days = (detection_date - latest_date).days if latest_date is not None else None
        future_evidence = evidence_age_days is not None and evidence_age_days < 0
        stale = evidence_age_days is None or evidence_age_days > max_stale_days
        evidence_status = (
            "STALE"
            if stale
            else "FUTURE_EVIDENCE"
            if future_evidence
            else "REVIEW_REQUIRED"
            if actual.fee_scope_status != "verified_wfs"
            else "NO_OVERCHARGE"
            if is_normal
            else "OVERCHARGE_CANDIDATE"
        )
        target = normal_evidence if is_normal else candidates
        target.append(
            WfsAnomalyCandidate(
                source_account_ref=actual.source_account_ref,
                store_id=actual.store_id,
                msku=actual.msku,
                actual_unit_fee=actual_unit,
                standard_unit_fee=standard_unit,
                unit_overcharge=diff,
                sample_units=sample_units,
                sample_orders=sample_orders,
                mode_count=mode_count,
                estimated_sample_overcharge=theoretical,
                historical_units=historical_units,
                sales_start_date=sales.sales_start_date if sales is not None else None,
                sales_end_date=sales.sales_end_date if sales is not None else None,
                legacy_estimated_overcharge=legacy_estimate,
                theoretical_overcharge=theoretical,
                net_sample_difference=net_difference,
                latest_settlement_date=latest_date,
                evidence_status=evidence_status,
                case_eligible=evidence_status == "OVERCHARGE_CANDIDATE",
                standard_source=matched_standard.source,
                rule_version=(
                    f"{WFS_LOW_PRICE_RULE_VERSION}:{matched_standard.rule_version}"[:64]
                    if price_aware
                    else matched_standard.rule_version
                ),
                sales_coverage_status=(sales.coverage_status if sales is not None else "missing"),
                sales_coverage_reason=(
                    sales.coverage_reason if sales is not None else "sales_evidence_missing"
                ),
                sales_coverage_start_date=(
                    sales.coverage_start_date if sales is not None else None
                ),
                sales_coverage_end_date=(sales.coverage_end_date if sales is not None else None),
                sales_source_watermark=(sales.source_watermark if sales is not None else None),
                fee_scope_status=actual.fee_scope_status,
                evidence_age_days=evidence_age_days,
            )
        )

    return WfsDetectionSummary(
        scanned=len(actual_fees),
        anomalies=len(candidates),
        missing_standard=missing_standard,
        insufficient_samples=insufficient_samples,
        normal=normal,
        candidates=tuple(candidates),
        unresolved_price=unresolved_price,
        normal_evidence=tuple(normal_evidence),
        additional_reviews=tuple(additional_reviews),
    )
