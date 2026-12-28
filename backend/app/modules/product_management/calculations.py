from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

from app.modules.business_rules.constants import DEFAULT_STORE_COMMISSION_RATE

CENT = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")
SIX_PLACES = Decimal("0.000001")
CM_PER_INCH = Decimal("2.54")
CUBIC_INCHES_PER_CUBIC_FOOT = Decimal("1728")
CUBIC_CENTIMETERS_PER_CUBIC_FOOT = Decimal("28316.846592")
GRAMS_PER_KILOGRAM = Decimal("1000")
DEFAULT_USD_CNY_RATE = Decimal("6.6")
DEFAULT_FIRST_LEG_COST_PER_KG_CNY = Decimal("12")
DEFAULT_FIRST_LEG_VOLUME_WEIGHT_DIVISOR = Decimal("6000")
DEFAULT_GRAMS_PER_LB = Decimal("453.6")
DEFAULT_WFS_DIMENSIONAL_DIVISOR = Decimal("2277.8")
DEFAULT_WFS_WEIGHT_PADDING_LB = Decimal("0.25")
DEFAULT_COMMISSION_RATE = DEFAULT_STORE_COMMISSION_RATE
DEFAULT_AFTER_SALES_RATE = Decimal("0.05")
DEFAULT_AD_COST_RATE = Decimal("0.15")
DEFAULT_SUGGESTED_MARGIN_RATE = Decimal("0.20")
DEFAULT_MINIMUM_MARGIN_RATE = Decimal("0.10")
DEFAULT_WFS_STORAGE_RATE_USD_PER_CUFT = Decimal("0.75")
SKU_PRICING_FORMULA_VERSION = "sku_pricing_formula_v2"
WFS_FORMULA_VERSION = "walmart_wfs_formula_v1"
WFS_LOW_PRICE_RULE_VERSION = "walmart_wfs_low_price_v1"
WFS_LOW_PRICE_THRESHOLD_USD = Decimal("10")
WFS_LOW_PRICE_SURCHARGE_USD = Decimal("1")
WFS_THRESHOLDS = (
    (Decimal("1"), Decimal("3.05")),
    (Decimal("2"), Decimal("4.15")),
    (Decimal("3"), Decimal("4.25")),
    (Decimal("4"), Decimal("4.15")),
    (Decimal("21"), Decimal("7.15")),
    (Decimal("31"), Decimal("2.15")),
    (Decimal("51"), Decimal("-2.85")),
)

type RootMissingCode = Literal[
    "missing_purchase_cost",
    "missing_first_leg_cost",
    "missing_gross_weight",
    "missing_package_dimensions",
    "missing_dimension_image",
    "invalid_pricing_rule",
]


@dataclass(frozen=True, slots=True)
class SkuPricingRule:
    usd_cny_rate: Decimal = DEFAULT_USD_CNY_RATE
    first_leg_cost_per_kg_cny: Decimal = DEFAULT_FIRST_LEG_COST_PER_KG_CNY
    first_leg_volume_weight_divisor: Decimal = DEFAULT_FIRST_LEG_VOLUME_WEIGHT_DIVISOR
    grams_per_lb: Decimal = DEFAULT_GRAMS_PER_LB
    wfs_dimensional_divisor: Decimal = DEFAULT_WFS_DIMENSIONAL_DIVISOR
    wfs_weight_padding_lb: Decimal = DEFAULT_WFS_WEIGHT_PADDING_LB
    commission_rate: Decimal = DEFAULT_COMMISSION_RATE
    after_sales_rate: Decimal = DEFAULT_AFTER_SALES_RATE
    ad_cost_rate: Decimal = DEFAULT_AD_COST_RATE
    suggested_margin_rate: Decimal = DEFAULT_SUGGESTED_MARGIN_RATE
    minimum_margin_rate: Decimal = DEFAULT_MINIMUM_MARGIN_RATE
    monthly_storage_rate_usd_per_cuft: Decimal | None = DEFAULT_WFS_STORAGE_RATE_USD_PER_CUFT
    storage_month_basis_days: int = 30
    pricing_storage_days: int = 30
    wfs_overrides: tuple[IdentityWfsOverride, ...] = ()
    wfs_rates: tuple[WfsFulfillmentRate, ...] = ()


@dataclass(frozen=True, slots=True)
class SkuPricingResult:
    calculation_status: Literal[
        "ok", "pricing_unavailable", "storage_unavailable", "invalid_denominator"
    ]
    root_missing_codes: tuple[RootMissingCode, ...]
    pricing_available: bool
    billing_root_complete: bool
    purchase_cost_cny: Decimal | None
    product_gross_weight_g: Decimal | None
    package_length_cm: Decimal | None
    package_width_cm: Decimal | None
    package_height_cm: Decimal | None
    gross_weight_kg: Decimal | None
    first_leg_volume_weight_kg: Decimal | None
    first_leg_chargeable_weight_kg: Decimal | None
    first_leg_fee_cny: Decimal | None
    first_leg_calc_status: Literal["ok", "unavailable"]
    wfs_actual_weight_lb: Decimal | None
    wfs_dimensional_weight_lb: Decimal | None
    wfs_chargeable_weight_lb: Decimal | None
    wfs_base_fee_usd: Decimal | None
    wfs_fulfillment_fee_usd: Decimal | None
    wfs_calc_status: Literal["ok", "unavailable"]
    wfs_calc_reason: str | None
    package_volume_cuft: Decimal | None
    daily_storage_fee_per_unit_usd: Decimal | None
    storage_fee_usd: Decimal | None
    storage_calc_status: Literal["ok", "unavailable"]
    fixed_cost_usd: Decimal | None
    suggested_price_usd: Decimal | None
    minimum_price_usd: Decimal | None
    clearance_price_usd: Decimal | None
    detail_messages: tuple[str, ...]
    wfs_fee_source: str = "excel_formula"
    formula_version: str = SKU_PRICING_FORMULA_VERSION
    wfs_formula_version: str = WFS_FORMULA_VERSION


def resolve_lingxing_first_leg_cny(
    amount: Decimal | None,
    currency_code: str | None,
    fx: Decimal | None,
) -> Decimal | None:
    """Use the provider unit cost without estimation or box allocation."""
    if amount is None or amount < 0:
        return None
    if currency_code not in {"CNY", "USD"}:
        return None
    if currency_code == "CNY" or amount == 0:
        return _money(amount)
    if fx is None or fx <= 0:
        return None
    return _money(amount * fx)


def calculate_sku_pricing(
    *,
    purchase_cost_cny: Decimal | None,
    product_gross_weight_g: Decimal | None,
    dimensions_cm: tuple[Decimal | None, Decimal | None, Decimal | None],
    image_count: int,
    rule: SkuPricingRule | None = None,
    storage_fee_usd: Decimal | None = None,
    first_leg_cost: Decimal | None = None,
    first_leg_currency: str | None = None,
    identity_id: UUID | None = None,
) -> SkuPricingResult:
    """Calculate SKU-level display costs without requiring a Product mapping."""
    if rule is None:
        rule = SkuPricingRule()
    measurement_rule_valid = (
        rule.first_leg_volume_weight_divisor > 0
        and rule.grams_per_lb > 0
        and rule.wfs_dimensional_divisor > 0
    )
    missing_purchase = purchase_cost_cny is None or purchase_cost_cny <= 0
    missing_weight = product_gross_weight_g is None or product_gross_weight_g <= 0
    missing_dimensions = any(value is None or value <= 0 for value in dimensions_cm)
    root_missing: list[RootMissingCode] = []
    if missing_purchase:
        root_missing.append("missing_purchase_cost")
    if missing_weight:
        root_missing.append("missing_gross_weight")
    if missing_dimensions:
        root_missing.append("missing_package_dimensions")
    if image_count < 2:
        root_missing.append("missing_dimension_image")

    gross_weight_kg: Decimal | None = None
    first_leg_volume_weight_kg: Decimal | None = None
    first_leg_chargeable_weight_kg: Decimal | None = None
    first_leg_fee_cny = resolve_lingxing_first_leg_cny(
        first_leg_cost, first_leg_currency, rule.usd_cny_rate
    )
    if first_leg_fee_cny is None:
        root_missing.append("missing_first_leg_cost")
    wfs_actual_weight_lb: Decimal | None = None
    wfs_dimensional_weight_lb: Decimal | None = None
    wfs_chargeable_weight_lb: Decimal | None = None
    wfs_base_fee_usd: Decimal | None = None
    wfs_fulfillment_fee_usd: Decimal | None = None
    package_volume_cuft: Decimal | None = None
    daily_storage_fee_per_unit_usd: Decimal | None = None

    if not missing_weight and not missing_dimensions and measurement_rule_valid:
        assert product_gross_weight_g is not None
        length, width, height = (value for value in dimensions_cm if value is not None)
        gross_weight_kg = (product_gross_weight_g / GRAMS_PER_KILOGRAM).quantize(
            SIX_PLACES, rounding=ROUND_HALF_UP
        )
        first_leg_volume_weight_kg = (
            length * width * height / rule.first_leg_volume_weight_divisor
        ).quantize(SIX_PLACES, rounding=ROUND_HALF_UP)
        first_leg_chargeable_weight_kg = max(gross_weight_kg, first_leg_volume_weight_kg).quantize(
            SIX_PLACES, rounding=ROUND_HALF_UP
        )

        wfs_actual_weight_lb = (product_gross_weight_g / rule.grams_per_lb).quantize(
            SIX_PLACES, rounding=ROUND_HALF_UP
        )
        wfs_dimensional_weight_lb = (
            Decimal(0)
            if product_gross_weight_g < rule.grams_per_lb
            else length * width * height / rule.wfs_dimensional_divisor
        ).quantize(SIX_PLACES, rounding=ROUND_HALF_UP)
        wfs_chargeable_weight_lb = (
            max(wfs_actual_weight_lb, wfs_dimensional_weight_lb) + rule.wfs_weight_padding_lb
        ).to_integral_value(rounding=ROUND_CEILING)
        wfs_base_fee_usd = _wfs_base_fee(wfs_chargeable_weight_lb)
        wfs_fulfillment_fee_usd = _money(
            Decimal("0.4") * wfs_chargeable_weight_lb + wfs_base_fee_usd
        )

    wfs_source = "excel_formula"
    wfs_failure = None
    if identity_id is not None and (rule.wfs_overrides or rule.wfs_rates):
        selected = select_wfs_fee(
            identity_id=identity_id,
            identity_overrides=rule.wfs_overrides,
            listing_overrides=(),
            rates=rule.wfs_rates,
            gross_weight_kg=gross_weight_kg,
            dimensions_cm=dimensions_cm,
        )
        if selected.status == "ok" and selected.amount is not None:
            wfs_source = selected.source
            if selected.currency_code == "USD":
                wfs_fulfillment_fee_usd = selected.amount
            elif selected.currency_code == "CNY" and rule.usd_cny_rate > 0:
                wfs_fulfillment_fee_usd = _money(selected.amount / rule.usd_cny_rate)
            else:
                wfs_failure = "wfs_conversion_unavailable"
        elif selected.status == "needs_confirm":
            wfs_failure = selected.reason or "ambiguous_wfs_rate"
        if wfs_failure:
            wfs_fulfillment_fee_usd = None
            wfs_source = "unavailable"

    if missing_dimensions:
        storage_fee_usd = None
    else:
        length, width, height = (value for value in dimensions_cm if value is not None)
        package_volume_cuft = (length * width * height / CUBIC_CENTIMETERS_PER_CUBIC_FOOT).quantize(
            SIX_PLACES, rounding=ROUND_HALF_UP
        )
        if storage_fee_usd is not None and storage_fee_usd >= 0:
            storage_fee_usd = _money(storage_fee_usd)
            if rule.pricing_storage_days > 0:
                daily_storage_fee_per_unit_usd = _money(
                    storage_fee_usd / Decimal(rule.pricing_storage_days)
                )
            elif storage_fee_usd == 0:
                daily_storage_fee_per_unit_usd = Decimal("0.0000")
        elif (
            rule.monthly_storage_rate_usd_per_cuft is not None
            and rule.monthly_storage_rate_usd_per_cuft >= 0
            and rule.storage_month_basis_days > 0
            and rule.pricing_storage_days >= 0
        ):
            storage_fee_usd = _money(
                package_volume_cuft
                * rule.monthly_storage_rate_usd_per_cuft
                * Decimal(rule.pricing_storage_days)
                / Decimal(rule.storage_month_basis_days)
            )
            daily_storage_fee_per_unit_usd = _money(
                package_volume_cuft
                * rule.monthly_storage_rate_usd_per_cuft
                / Decimal(rule.storage_month_basis_days)
            )

    denominators = (
        Decimal(1)
        - rule.commission_rate
        - rule.after_sales_rate
        - rule.ad_cost_rate
        - rule.suggested_margin_rate,
        Decimal(1)
        - rule.commission_rate
        - rule.after_sales_rate
        - rule.ad_cost_rate
        - rule.minimum_margin_rate,
        Decimal(1) - rule.commission_rate,
    )
    invalid_rule = not is_sku_pricing_rule_valid(rule)
    if invalid_rule:
        root_missing.append("invalid_pricing_rule")

    billing_root_complete = wfs_failure is None and not any(
        code
        in {
            "missing_purchase_cost",
            "missing_first_leg_cost",
            "missing_gross_weight",
            "missing_package_dimensions",
            "invalid_pricing_rule",
        }
        for code in root_missing
    )
    fixed_cost_usd: Decimal | None = None
    prices: tuple[Decimal | None, Decimal | None, Decimal | None] = (None, None, None)
    if billing_root_complete and storage_fee_usd is not None:
        assert purchase_cost_cny is not None
        assert first_leg_fee_cny is not None
        assert wfs_fulfillment_fee_usd is not None
        fixed_cost_usd = _money(
            (purchase_cost_cny + first_leg_fee_cny) / rule.usd_cny_rate
            + wfs_fulfillment_fee_usd
            + storage_fee_usd
        )
        prices = (
            _price(fixed_cost_usd, denominators[0]),
            _price(fixed_cost_usd, denominators[1]),
            _price(fixed_cost_usd, denominators[2]),
        )

    calculation_status: Literal[
        "ok", "pricing_unavailable", "storage_unavailable", "invalid_denominator"
    ] = "ok"
    if invalid_rule:
        calculation_status = "invalid_denominator"
    elif not billing_root_complete:
        calculation_status = "pricing_unavailable"
    elif storage_fee_usd is None:
        calculation_status = "storage_unavailable"
    detail_messages: list[str] = list(root_missing)
    if storage_fee_usd is None and not missing_dimensions:
        detail_messages.append("storage_rate_not_available")
    return SkuPricingResult(
        calculation_status=calculation_status,
        root_missing_codes=tuple(root_missing),
        pricing_available=calculation_status == "ok",
        billing_root_complete=billing_root_complete,
        purchase_cost_cny=purchase_cost_cny,
        product_gross_weight_g=product_gross_weight_g,
        package_length_cm=dimensions_cm[0],
        package_width_cm=dimensions_cm[1],
        package_height_cm=dimensions_cm[2],
        gross_weight_kg=gross_weight_kg,
        first_leg_volume_weight_kg=first_leg_volume_weight_kg,
        first_leg_chargeable_weight_kg=first_leg_chargeable_weight_kg,
        first_leg_fee_cny=first_leg_fee_cny,
        first_leg_calc_status=("ok" if first_leg_fee_cny is not None else "unavailable"),
        wfs_actual_weight_lb=wfs_actual_weight_lb,
        wfs_dimensional_weight_lb=wfs_dimensional_weight_lb,
        wfs_chargeable_weight_lb=wfs_chargeable_weight_lb,
        wfs_base_fee_usd=wfs_base_fee_usd,
        wfs_fulfillment_fee_usd=wfs_fulfillment_fee_usd,
        wfs_calc_status=("ok" if wfs_fulfillment_fee_usd is not None else "unavailable"),
        wfs_fee_source=wfs_source,
        wfs_calc_reason=wfs_failure
        or (
            None
            if wfs_fulfillment_fee_usd is not None
            else "invalid_pricing_rule"
            if not measurement_rule_valid
            else "missing_weight_or_dimensions"
        ),
        package_volume_cuft=package_volume_cuft,
        daily_storage_fee_per_unit_usd=daily_storage_fee_per_unit_usd,
        storage_fee_usd=storage_fee_usd,
        storage_calc_status="ok" if storage_fee_usd is not None else "unavailable",
        fixed_cost_usd=fixed_cost_usd,
        suggested_price_usd=prices[0],
        minimum_price_usd=prices[1],
        clearance_price_usd=prices[2],
        detail_messages=tuple(detail_messages),
    )


def is_sku_pricing_rule_valid(rule: SkuPricingRule) -> bool:
    return (
        rule.usd_cny_rate > 0
        and rule.first_leg_volume_weight_divisor > 0
        and rule.grams_per_lb > 0
        and rule.wfs_dimensional_divisor > 0
        and Decimal(1)
        - rule.commission_rate
        - rule.after_sales_rate
        - rule.ad_cost_rate
        - rule.suggested_margin_rate
        > 0
        and Decimal(1)
        - rule.commission_rate
        - rule.after_sales_rate
        - rule.ad_cost_rate
        - rule.minimum_margin_rate
        > 0
        and Decimal(1) - rule.commission_rate > 0
    )


@dataclass(frozen=True, slots=True)
class ListingWfsOverride:
    listing_id: UUID
    amount: Decimal | None
    currency_code: str | None
    is_primary: bool
    is_active: bool


@dataclass(frozen=True, slots=True)
class WfsFulfillmentRate:
    rate_key: str
    amount: Decimal
    currency_code: Literal["USD", "CNY"]
    min_weight_kg: Decimal | None = None
    max_weight_kg: Decimal | None = None
    max_longest_side_cm: Decimal | None = None


@dataclass(frozen=True, slots=True)
class IdentityWfsOverride:
    identity_id: UUID
    amount: Decimal
    currency_code: Literal["USD", "CNY"]
    is_active: bool = True


@dataclass(frozen=True, slots=True)
class WfsFeeResult:
    status: Literal["ok", "missing_rate", "missing_dimension", "missing_weight", "needs_confirm"]
    reason: str | None
    source: str
    amount: Decimal | None
    currency_code: str | None
    rule_key: str | None = None


@dataclass(frozen=True, slots=True)
class StorageResult:
    status: Literal["ok", "missing_rate", "missing_dimension"]
    package_volume_cuft: Decimal | None
    daily_fee_usd: Decimal | None
    estimated_fee_usd: Decimal | None


@dataclass(frozen=True, slots=True)
class PricingRule:
    usd_cny_rate: Decimal | None
    platform_commission_rate: Decimal | None
    first_leg_cost_per_kg_cny: Decimal
    suggested_margin: Decimal
    minimum_margin: Decimal
    clearance_margin: Decimal
    storage_month_basis_days: int
    pricing_storage_days: int
    include_first_leg_fee: bool
    include_wfs_fulfillment_fee: bool
    include_storage_fee: bool
    other_fixed_cost_cny: Decimal
    roi_base: Literal["purchase_cost", "total_cost"]
    grade_a_min_margin: Decimal
    grade_a_min_roi: Decimal
    grade_b_min_margin: Decimal
    grade_b_min_roi: Decimal
    rounding_mode: Literal["none"] = "none"


@dataclass(frozen=True, slots=True)
class PricingResult:
    status: str
    first_leg_status: str
    first_leg_fee_cny: Decimal | None
    suggested_price_usd: Decimal | None
    minimum_price_usd: Decimal | None
    clearance_price_usd: Decimal | None
    suggested_gross_margin_rate: Decimal | None
    suggested_roi: Decimal | None
    product_grade: str
    grade_reason: str
    commission_source: str
    breakdown: dict[str, object]


def select_wfs_fee(
    *,
    identity_id: UUID,
    identity_overrides: tuple[IdentityWfsOverride, ...],
    listing_overrides: tuple[ListingWfsOverride, ...],
    rates: tuple[WfsFulfillmentRate, ...],
    gross_weight_kg: Decimal | None,
    dimensions_cm: tuple[Decimal | None, Decimal | None, Decimal | None],
) -> WfsFeeResult:
    identity_matches = [
        item for item in identity_overrides if item.identity_id == identity_id and item.is_active
    ]
    if len(identity_matches) > 1:
        return _wfs_conflict()
    if identity_matches:
        identity_item = identity_matches[0]
        return WfsFeeResult(
            "ok",
            None,
            "manual_sku_override",
            _money(identity_item.amount),
            identity_item.currency_code,
        )

    active = [
        item
        for item in listing_overrides
        if item.is_active and item.amount is not None and item.currency_code is not None
    ]
    primary = [item for item in active if item.is_primary]
    if len(primary) == 1:
        listing_item = primary[0]
        assert listing_item.amount is not None
        return WfsFeeResult(
            "ok",
            None,
            "manual_primary_listing_override",
            _money(listing_item.amount),
            listing_item.currency_code,
        )
    if len(primary) > 1:
        return _wfs_conflict()
    if len(active) == 1:
        listing_item = active[0]
        assert listing_item.amount is not None
        return WfsFeeResult(
            "ok",
            None,
            "manual_single_listing_override",
            _money(listing_item.amount),
            listing_item.currency_code,
        )
    if len(active) > 1:
        values = {(item.amount, item.currency_code) for item in active}
        if len(values) != 1:
            return _wfs_conflict()
        amount, currency = values.pop()
        assert amount is not None
        return WfsFeeResult(
            "ok", None, "manual_consistent_listing_override", _money(amount), currency
        )

    if not rates:
        return WfsFeeResult(
            "missing_rate", "rate_config_not_available", "calculated_rule", None, None
        )
    needs_weight = any(
        rate.min_weight_kg is not None or rate.max_weight_kg is not None for rate in rates
    )
    if needs_weight and (gross_weight_kg is None or gross_weight_kg <= 0):
        return WfsFeeResult("missing_weight", "gross_weight_missing", "calculated_rule", None, None)
    needs_dimension = any(rate.max_longest_side_cm is not None for rate in rates)
    if needs_dimension and any(value is None or value <= 0 for value in dimensions_cm):
        return WfsFeeResult(
            "missing_dimension", "package_dimension_missing", "calculated_rule", None, None
        )
    longest = max((value for value in dimensions_cm if value is not None), default=None)
    matches: list[WfsFulfillmentRate] = []
    for rate in rates:
        if rate.amount < 0:
            continue
        if rate.min_weight_kg is not None and gross_weight_kg is not None:
            if gross_weight_kg < rate.min_weight_kg:
                continue
        if rate.max_weight_kg is not None and gross_weight_kg is not None:
            if gross_weight_kg > rate.max_weight_kg:
                continue
        if rate.max_longest_side_cm is not None and longest is not None:
            if longest > rate.max_longest_side_cm:
                continue
        matches.append(rate)
    if len(matches) > 1:
        return WfsFeeResult(
            "needs_confirm",
            "multiple_matching_wfs_rates",
            "needs_confirm",
            None,
            None,
        )
    if matches:
        rate = matches[0]
        return WfsFeeResult(
            "ok", None, "calculated_rule", _money(rate.amount), rate.currency_code, rate.rate_key
        )
    return WfsFeeResult(
        "missing_rate", "matching_rate_not_available", "calculated_rule", None, None
    )


def calculate_storage(
    *,
    dimensions_cm: tuple[Decimal | None, Decimal | None, Decimal | None],
    monthly_rate_usd_per_cuft: Decimal | None,
    storage_month_basis_days: int,
    pricing_storage_days: int,
) -> StorageResult:
    if monthly_rate_usd_per_cuft is None:
        return StorageResult("missing_rate", None, None, None)
    if any(value is None or value <= 0 for value in dimensions_cm):
        return StorageResult("missing_dimension", None, None, None)
    if monthly_rate_usd_per_cuft < 0 or storage_month_basis_days <= 0 or pricing_storage_days < 0:
        return StorageResult("missing_rate", None, None, None)
    length, width, height = (value for value in dimensions_cm if value is not None)
    volume_cuft = (
        (length / CM_PER_INCH)
        * (width / CM_PER_INCH)
        * (height / CM_PER_INCH)
        / CUBIC_INCHES_PER_CUBIC_FOOT
    )
    daily = volume_cuft * monthly_rate_usd_per_cuft / Decimal(storage_month_basis_days)
    return StorageResult(
        "ok",
        volume_cuft.quantize(SIX_PLACES, rounding=ROUND_HALF_UP),
        _money(daily),
        _money(daily * Decimal(pricing_storage_days)),
    )


def calculate_pricing(
    *,
    purchase_cost_cny: Decimal | None,
    gross_weight_kg: Decimal | None,
    wfs: WfsFeeResult,
    storage: StorageResult,
    rule: PricingRule,
    manual_min_price_usd: Decimal | None = None,
    purchase_cost_source: str = "input",
    first_leg_cost: Decimal | None = None,
    first_leg_currency: str | None = None,
) -> PricingResult:
    commission_rate = rule.platform_commission_rate or Decimal(0)
    commission_source = "default_zero" if rule.platform_commission_rate is None else "configured"
    first_leg_fee: Decimal | None = None
    first_leg_status = "not_included" if not rule.include_first_leg_fee else "not_calculated"

    def failure(status: str) -> PricingResult:
        return _pricing_failure(
            status,
            commission_source,
            wfs,
            storage,
            rule=rule,
            purchase_cost_cny=purchase_cost_cny,
            purchase_cost_source=purchase_cost_source,
            first_leg_fee_cny=first_leg_fee,
            first_leg_status=first_leg_status,
        )

    if rule.usd_cny_rate is None or not rule.usd_cny_rate.is_finite() or rule.usd_cny_rate <= 0:
        return failure("missing_fx_rate")
    if purchase_cost_cny is None:
        return failure("missing_purchase_cost")
    if rule.include_first_leg_fee:
        first_leg_fee = resolve_lingxing_first_leg_cny(
            first_leg_cost, first_leg_currency, rule.usd_cny_rate
        )
        if first_leg_fee is None:
            first_leg_status = "missing_first_leg_cost"
            return failure("missing_first_leg_cost")
        first_leg_status = "ok"
    if rule.include_wfs_fulfillment_fee and wfs.status != "ok":
        wfs_status = "missing_wfs_rate" if wfs.status == "missing_rate" else wfs.status
        return failure(wfs_status)
    if rule.include_storage_fee and storage.status != "ok":
        storage_status = (
            "missing_storage_rate" if storage.status == "missing_rate" else storage.status
        )
        return failure(storage_status)
    if not (rule.suggested_margin >= rule.minimum_margin >= rule.clearance_margin):
        return failure("invalid_pricing_rule_config")

    wfs_cny = _to_cny(wfs.amount, wfs.currency_code, rule.usd_cny_rate)
    if rule.include_wfs_fulfillment_fee and wfs_cny is None:
        return failure("needs_confirm")
    storage_cny = (
        _money(storage.estimated_fee_usd * rule.usd_cny_rate)
        if storage.estimated_fee_usd is not None
        else None
    )
    included_costs = purchase_cost_cny + rule.other_fixed_cost_cny
    if rule.include_first_leg_fee and first_leg_fee is not None:
        included_costs += first_leg_fee
    if rule.include_wfs_fulfillment_fee and wfs_cny is not None:
        included_costs += wfs_cny
    if rule.include_storage_fee and storage_cny is not None:
        included_costs += storage_cny
    included_costs = _money(included_costs)

    prices: list[Decimal] = []
    targets = (rule.suggested_margin, rule.minimum_margin, rule.clearance_margin)
    price_breakdowns: list[dict[str, object]] = []
    for target in targets:
        denominator = rule.usd_cny_rate * (Decimal(1) - commission_rate - target)
        if denominator <= 0:
            return failure("invalid_pricing_denominator")
        raw_price = included_costs / denominator
        final_price = _round_price_up(raw_price)
        prices.append(final_price)
        price_breakdowns.append(
            {
                "target_margin_rate": _decimal_text(target),
                "denominator": _decimal_text(denominator),
                "raw_price_usd": _decimal_text(raw_price),
                "final_price_usd": _decimal_text(final_price),
                "rounding_mode": rule.rounding_mode,
                "source": "calculated_rule",
            }
        )
    if manual_min_price_usd is not None:
        floor = max(prices[2], _round_price_up(manual_min_price_usd))
        calculated_prices = prices
        prices = [max(price, floor) for price in calculated_prices]
        for index, price in enumerate(prices):
            price_breakdowns[index]["final_price_usd"] = _decimal_text(price)
            price_breakdowns[index]["source"] = (
                "manual_override" if price > calculated_prices[index] else "calculated_rule"
            )
    if not prices[0] >= prices[1] >= prices[2]:
        return failure("invalid_pricing_rule_config")

    revenue = prices[0] * rule.usd_cny_rate
    if revenue <= 0:
        return failure("invalid_revenue")
    commission = revenue * commission_rate
    gross_profit = revenue - commission - included_costs
    margin = gross_profit / revenue
    roi_denominator = purchase_cost_cny if rule.roi_base == "purchase_cost" else included_costs
    if roi_denominator <= 0:
        roi_status = (
            "missing_purchase_cost" if rule.roi_base == "purchase_cost" else "invalid_roi_base"
        )
        return failure(roi_status)
    roi = gross_profit / roi_denominator
    grade = "C"
    if margin >= rule.grade_a_min_margin and roi >= rule.grade_a_min_roi:
        grade = "A"
    elif margin >= rule.grade_b_min_margin and roi >= rule.grade_b_min_roi:
        grade = "B"

    breakdown: dict[str, object] = {
        "currency_code": "CNY",
        "price_currency_code": "USD",
        "usd_cny_rate": _decimal_text(rule.usd_cny_rate),
        "commission_source": commission_source,
        "platform_commission_rate": _decimal_text(commission_rate),
        "purchase_cost_cny": _decimal_text(purchase_cost_cny),
        "purchase_cost_source": purchase_cost_source,
        "first_leg_fee_cny": _optional_decimal_text(first_leg_fee),
        "first_leg_included": rule.include_first_leg_fee,
        "wfs_fulfillment_fee_cny": _optional_decimal_text(wfs_cny),
        "wfs_fee_source": wfs.source,
        "wfs_included": rule.include_wfs_fulfillment_fee,
        "package_volume_cuft": _optional_decimal_text(storage.package_volume_cuft),
        "daily_storage_fee_per_unit_usd": _optional_decimal_text(storage.daily_fee_usd),
        "daily_storage_fee_per_unit_cny": _optional_decimal_text(
            _money(storage.daily_fee_usd * rule.usd_cny_rate)
            if storage.daily_fee_usd is not None
            else None
        ),
        "estimated_storage_fee_usd": _optional_decimal_text(storage.estimated_fee_usd),
        "estimated_storage_fee_cny": _optional_decimal_text(storage_cny),
        "storage_included": rule.include_storage_fee,
        "other_fixed_cost_cny": _decimal_text(rule.other_fixed_cost_cny),
        "included_costs_cny": _decimal_text(included_costs),
        "revenue_cny": _decimal_text(revenue),
        "commission_cny": _decimal_text(commission),
        "gross_profit_cny": _decimal_text(gross_profit),
        "gross_margin_rate": _decimal_text(margin),
        "roi": _decimal_text(roi),
        "roi_base": rule.roi_base,
        "price_calculations": price_breakdowns,
        "manual_min_price_usd": _optional_decimal_text(manual_min_price_usd),
        "components": _cost_components(
            rule=rule,
            purchase_cost_cny=purchase_cost_cny,
            purchase_cost_source=purchase_cost_source,
            first_leg_fee_cny=first_leg_fee,
            first_leg_status=first_leg_status,
            wfs=wfs,
            storage=storage,
            commission_cny=commission,
            commission_source=commission_source,
        ),
    }
    return PricingResult(
        status="ok",
        first_leg_status=first_leg_status,
        first_leg_fee_cny=first_leg_fee,
        suggested_price_usd=prices[0],
        minimum_price_usd=prices[1],
        clearance_price_usd=prices[2],
        suggested_gross_margin_rate=margin.quantize(SIX_PLACES, rounding=ROUND_HALF_UP),
        suggested_roi=roi.quantize(SIX_PLACES, rounding=ROUND_HALF_UP),
        product_grade=grade,
        grade_reason=f"calculated_grade_{grade.lower()}",
        commission_source=commission_source,
        breakdown=breakdown,
    )


def _wfs_conflict() -> WfsFeeResult:
    return WfsFeeResult(
        "needs_confirm",
        "multiple_listing_wfs_overrides",
        "needs_confirm",
        None,
        None,
    )


def _pricing_failure(
    status: str,
    commission_source: str,
    wfs: WfsFeeResult,
    storage: StorageResult,
    *,
    rule: PricingRule,
    purchase_cost_cny: Decimal | None,
    purchase_cost_source: str,
    first_leg_fee_cny: Decimal | None,
    first_leg_status: str = "not_calculated",
) -> PricingResult:
    return PricingResult(
        status=status,
        first_leg_status=first_leg_status,
        first_leg_fee_cny=first_leg_fee_cny,
        suggested_price_usd=None,
        minimum_price_usd=None,
        clearance_price_usd=None,
        suggested_gross_margin_rate=None,
        suggested_roi=None,
        product_grade="exception",
        grade_reason=status,
        commission_source=commission_source,
        breakdown={
            "status": status,
            "wfs_calc_status": wfs.status,
            "wfs_calc_reason": wfs.reason,
            "storage_calc_status": storage.status,
            "components": _cost_components(
                rule=rule,
                purchase_cost_cny=purchase_cost_cny,
                purchase_cost_source=purchase_cost_source,
                first_leg_fee_cny=first_leg_fee_cny,
                first_leg_status=first_leg_status,
                wfs=wfs,
                storage=storage,
                commission_cny=None,
                commission_source=commission_source,
            ),
        },
    )


def _cost_components(
    *,
    rule: PricingRule,
    purchase_cost_cny: Decimal | None,
    purchase_cost_source: str,
    first_leg_fee_cny: Decimal | None,
    first_leg_status: str,
    wfs: WfsFeeResult,
    storage: StorageResult,
    commission_cny: Decimal | None,
    commission_source: str,
) -> list[dict[str, object]]:
    return [
        {
            "name": "purchase_cost",
            "amount": _optional_decimal_text(purchase_cost_cny),
            "currency": "CNY" if purchase_cost_cny is not None else None,
            "source": _purchase_component_source(purchase_cost_source),
            "included": True,
            "status": "ok" if purchase_cost_cny is not None else "missing",
            "reason": None if purchase_cost_cny is not None else "purchase_cost_missing",
        },
        {
            "name": "first_leg",
            "amount": _optional_decimal_text(first_leg_fee_cny),
            "currency": "CNY",
            "source": "lingxing_detail",
            "included": rule.include_first_leg_fee,
            "status": _component_status(first_leg_status, rule.include_first_leg_fee),
            "reason": first_leg_status if first_leg_status not in {"ok", "not_included"} else None,
        },
        {
            "name": "wfs_fulfillment",
            "amount": _optional_decimal_text(wfs.amount),
            "currency": wfs.currency_code if wfs.currency_code in {"USD", "CNY"} else None,
            "source": _wfs_component_source(wfs),
            "included": rule.include_wfs_fulfillment_fee,
            "status": _component_status(wfs.status, rule.include_wfs_fulfillment_fee),
            "reason": wfs.reason,
        },
        {
            "name": "estimated_storage",
            "amount": _optional_decimal_text(storage.estimated_fee_usd),
            "currency": "USD",
            "source": "storage_rate_config" if storage.status == "ok" else "missing",
            "included": rule.include_storage_fee,
            "status": _component_status(storage.status, rule.include_storage_fee),
            "reason": (
                None
                if storage.status == "ok"
                else "storage_rate_not_available"
                if storage.status == "missing_rate"
                else "package_dimension_missing"
            ),
        },
        {
            "name": "other_fixed_cost",
            "amount": _decimal_text(rule.other_fixed_cost_cny),
            "currency": "CNY",
            "source": "pricing_rule_config",
            "included": True,
            "status": "ok",
            "reason": None,
        },
        {
            "name": "commission",
            "amount": _optional_decimal_text(commission_cny),
            "currency": "CNY",
            "source": "default_zero"
            if commission_source == "default_zero"
            else "pricing_rule_config",
            "included": False,
            "status": "ok" if commission_cny is not None else "not_calculated",
            "reason": None if commission_cny is not None else "commission_not_calculated",
        },
    ]


def _purchase_component_source(source: str) -> str:
    if source == "product_core_manual":
        return "manual_override"
    if source in {"lingxing_profile", "lingxing_detail"}:
        return "lingxing_detail"
    return "missing"


def _wfs_component_source(wfs: WfsFeeResult) -> str:
    if wfs.source.startswith("manual_") or wfs.source == "manual_override":
        return "manual_override"
    if wfs.status == "ok" and wfs.source == "calculated_rule":
        return "wfs_rate_config"
    return "missing"


def _component_status(status: str, included: bool) -> str:
    if not included:
        return "not_included"
    if status == "ok":
        return "ok"
    if status == "needs_confirm":
        return "needs_confirm"
    if status.startswith("missing_"):
        return "missing"
    return "not_calculated"


def _to_cny(amount: Decimal | None, currency_code: str | None, fx: Decimal) -> Decimal | None:
    if amount is None or currency_code is None:
        return None
    if currency_code == "CNY":
        return _money(amount)
    if currency_code == "USD":
        return _money(amount * fx)
    return None


def _money(value: Decimal) -> Decimal:
    return value.quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def _price(fixed_cost_usd: Decimal, denominator: Decimal) -> Decimal:
    return (fixed_cost_usd / denominator).quantize(CENT, rounding=ROUND_HALF_UP)


def _wfs_base_fee(chargeable_weight_lb: Decimal) -> Decimal:
    for threshold, fee in reversed(WFS_THRESHOLDS):
        if chargeable_weight_lb >= threshold:
            return fee
    return WFS_THRESHOLDS[0][1]


def _round_price_up(value: Decimal) -> Decimal:
    rounded = value.quantize(CENT, rounding=ROUND_HALF_UP)
    return rounded if rounded >= value else rounded + CENT


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


def _optional_decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else _decimal_text(value)


def is_wfs_standard_item(
    *,
    gross_weight_g: Decimal | None,
    dimensions_cm: tuple[Decimal | None, Decimal | None, Decimal | None],
) -> bool | None:
    """Classify the official standard-item scope; missing dimensions are not evidence."""
    if gross_weight_g is None or not gross_weight_g.is_finite() or gross_weight_g <= 0:
        return None
    if any(value is None or not value.is_finite() or value <= 0 for value in dimensions_cm):
        return None
    sides = sorted(value / CM_PER_INCH for value in dimensions_cm if value is not None)
    return (
        gross_weight_g / DEFAULT_GRAMS_PER_LB <= 150
        and sides[2] <= 108
        and sides[2] + 2 * (sides[0] + sides[1]) <= 165
    )


def wfs_low_price_surcharge_usd(
    retail_unit_price_usd: Decimal | None, *, standard_item: bool
) -> Decimal | None:
    """Listing/order-specific add-on; never change the SKU-level base fee.

    Walmart standard-item rule: retail price strictly below USD 10 adds USD 1.
    Missing or invalid price is not equivalent to a price of USD 10 or more.
    """
    if not standard_item:
        return Decimal("0")
    if (
        retail_unit_price_usd is None
        or not retail_unit_price_usd.is_finite()
        or retail_unit_price_usd <= 0
    ):
        return None
    return (
        WFS_LOW_PRICE_SURCHARGE_USD
        if retail_unit_price_usd < WFS_LOW_PRICE_THRESHOLD_USD
        else Decimal("0")
    )
