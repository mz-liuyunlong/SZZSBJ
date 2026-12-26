# ruff: noqa: E501
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.fx_rates.reader import load_usd_cny_rates, usd_cny_rate_for
from app.modules.product_management.calculations import calculate_sku_pricing, is_wfs_standard_item
from app.modules.product_management.repository import ProductManagementRepository
from app.modules.product_management.service import ProductManagementService


@dataclass(frozen=True, slots=True)
class DailySalesCostResolution:
    """Product Management cost projection reused by Daily Sales and Order Profit."""

    owner_ref: str | None
    purchase_cost_unit_cny: Decimal | None
    first_leg_cost_unit_cny: Decimal | None
    wfs_fee_unit_usd: Decimal | None
    storage_fee_unit_usd: Decimal | None
    exchange_rate: Decimal | None
    fx_date: object | None
    fx_source: str | None
    rule_version: str
    calculation_status: str
    root_missing_codes: tuple[str, ...]
    standard_item: bool | None = None


def normalize_sku_key(value: object) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().casefold()
    return normalized or None


SKU_ALIAS_FIELDS = (
    "product_sku",
    "identity_sku",
    "current_sku",
)


def unique_sku_alias_owners(
    rows: Iterable[Mapping[str, object]],
) -> dict[str, str]:
    """Resolve aliases only when exactly one identity owns the key.

    Input rows must already be scoped to one source account.
    """
    candidates: dict[str, set[str]] = {}

    for row in rows:
        identity = row["identity_id"]

        if identity is None:
            continue

        for field in SKU_ALIAS_FIELDS:
            alias = normalize_sku_key(row[field])

            if alias is not None:
                candidates.setdefault(alias, set()).add(str(identity))

    return {
        alias: next(iter(identities))
        for alias, identities in candidates.items()
        if len(identities) == 1
    }


def load_daily_sales_costs(
    session: Session,
    *,
    source_account_ref: str,
    at: datetime | None = None,
    business_date: date | None = None,
    sku_keys=None,
) -> dict[str, DailySalesCostResolution]:
    """Resolve SKU costs with the exact Product Management pricing formula and defaults.

    Product Management calculates costs dynamically even when no persisted pricing projection or
    pricing-rule row exists. Daily Sales must follow that behavior instead of depending on the
    optional pricing projection tables.
    """

    params: dict[str, object] = {"account": source_account_ref}
    alias_filter = ""
    if sku_keys is not None:
        sku_keys = {k for x in sku_keys if (k := normalize_sku_key(x))}
        if not sku_keys:
            return {}
        params["sku_keys"] = sorted(sku_keys)
        # Keep every potential alias owner. Non-ASCII or control characters
        # fall through to Python's strip/casefold, including e.g. ß -> ss.
        fields = (
            "i.lingxing_sku_code",
            "c.lingxing_sku_code",
            "(case when i.mapping_status='confirmed' then p.sku end)",
        )
        alias_filter = (
            " AND ("
            + " OR ".join(
                f'lower(trim({key}) COLLATE "C") = ANY(:sku_keys) OR '
                f"""{key} COLLATE "C" ~ '[^ -~]'"""
                for key in fields
            )
            + ") "
        )

    effective_at = at or datetime.now(UTC)
    repository = ProductManagementRepository(session)
    effective_rule = repository.get_effective_rule(effective_at, source_account_ref)
    pricing_rule = ProductManagementService._sku_pricing_rule(
        effective_rule,
        business_month=(
            business_date or effective_at.astimezone(ZoneInfo("America/Los_Angeles")).date()
        ).month,
    )
    rule_version = (
        effective_rule.version if effective_rule is not None else "sku-pricing-defaults-v1"
    )
    day = business_date or effective_at.astimezone(ZoneInfo("America/Los_Angeles")).date()

    rates = load_usd_cny_rates(session)
    fx = usd_cny_rate_for(rates, day)

    if fx is not None and (not fx.is_finite() or fx <= 0):
        fx = None

    fx_date = day.replace(day=1) if fx is not None else None
    fx_source = "lingxing_my_rate" if fx is not None else "lingxing_my_rate_missing"

    # Keep current cost inputs, but convert using the sale month.
    # Zero here is an unavailable-rate sentinel, not a published FX rate.
    pricing_rule = replace(
        pricing_rule,
        usd_cny_rate=fx if fx is not None else Decimal("0"),
    )

    rows = (
        session.execute(
            text(
                "select i.id identity_id,i.mapping_status,i.updated_at identity_updated_at,"
                "case when i.mapping_status='confirmed' then p.sku end product_sku,"
                "i.lingxing_sku_code identity_sku,c.lingxing_sku_code current_sku,"
                "coalesce(nullif(trim(c.owner_name),''),nullif(trim(c.owner_uid),'')) owner_ref,"
                "case when c.purchase_cost_currency_code='CNY' "
                "then c.purchase_cost_cny end purchase_cost_cny,"
                "c.us_first_leg_cost,c.us_first_leg_currency,"
                "c.product_gross_weight_g,c.package_length_cm,c.package_width_cm,c.package_height_cm,"
                "c.source_observed_at,coalesce(img.image_count,0) image_count "
                "from dwd_lingxing_sku_identity_index i "
                "left join products p on p.id=i.product_id and p.deleted_at is null "
                "left join dwd_lingxing_sku_product_info_current c on c.identity_id=i.id "
                "and c.source_account_ref=i.source_account_ref "
                "left join lateral (select count(*) image_count from dwd_lingxing_sku_product_images x "
                "where c.source_snapshot_id is not null and x.source_snapshot_id=c.source_snapshot_id) img on true "
                "where i.source_account_ref=:account and i.is_active=true "
                + alias_filter
                + "order by case when i.mapping_status='confirmed' then 0 else 1 end,"
                "c.source_observed_at desc nulls last,i.updated_at desc"
            ),
            params,
        )
        .mappings()
        .all()
    )

    alias_owners = unique_sku_alias_owners(rows)

    resolved: dict[str, DailySalesCostResolution] = {}

    for row in rows:
        identity_id = str(row["identity_id"])

        aliases = {
            alias
            for field in SKU_ALIAS_FIELDS
            if (alias := normalize_sku_key(row[field])) is not None
            and alias_owners.get(alias) == identity_id
        }

        if sku_keys is not None:
            aliases &= sku_keys
        if not aliases:
            continue
        calculation = calculate_sku_pricing(
            identity_id=UUID(identity_id)
            if pricing_rule.wfs_overrides or pricing_rule.wfs_rates
            else None,
            purchase_cost_cny=row["purchase_cost_cny"],
            product_gross_weight_g=row["product_gross_weight_g"],
            dimensions_cm=(
                row["package_length_cm"],
                row["package_width_cm"],
                row["package_height_cm"],
            ),
            image_count=int(row["image_count"] or 0),
            rule=pricing_rule,
            first_leg_cost=row["us_first_leg_cost"],
            first_leg_currency=row["us_first_leg_currency"],
        )
        value = DailySalesCostResolution(
            owner_ref=row["owner_ref"],
            purchase_cost_unit_cny=calculation.purchase_cost_cny,
            first_leg_cost_unit_cny=calculation.first_leg_fee_cny,
            wfs_fee_unit_usd=calculation.wfs_fulfillment_fee_usd,
            storage_fee_unit_usd=calculation.daily_storage_fee_per_unit_usd,
            exchange_rate=fx,
            fx_date=fx_date,
            fx_source=fx_source,
            rule_version=rule_version,
            calculation_status=calculation.calculation_status,
            root_missing_codes=tuple(calculation.root_missing_codes),
            standard_item=is_wfs_standard_item(
                gross_weight_g=calculation.product_gross_weight_g,
                dimensions_cm=(
                    calculation.package_length_cm,
                    calculation.package_width_cm,
                    calculation.package_height_cm,
                ),
            ),
        )
        for alias in sorted(aliases):
            if alias not in resolved:
                resolved[alias] = value

    return resolved
