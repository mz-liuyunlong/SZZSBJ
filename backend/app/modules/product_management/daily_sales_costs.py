# ruff: noqa: E501
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.fx_rates.reader import load_usd_cny_rates, usd_cny_rate_for
from app.modules.product_management.calculations import (
    calculate_sku_pricing,
    is_wfs_standard_item,
    select_wfs_fee,
)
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


def _wfs_amount(calc, ident, overrides, tiers, fx):
    if not overrides and not tiers:
        return calc.wfs_fulfillment_fee_usd
    v = select_wfs_fee(
        identity_id=UUID(str(ident)),
        identity_overrides=overrides,
        listing_overrides=(),
        rates=tiers,
        gross_weight_kg=calc.gross_weight_kg,
        dimensions_cm=(calc.package_length_cm, calc.package_width_cm, calc.package_height_cm),
    )
    if v.status == "needs_confirm":
        return None
    if v.status != "ok" or v.amount is None:
        return calc.wfs_fulfillment_fee_usd
    if v.currency_code == "USD":
        return v.amount
    if v.currency_code == "CNY" and fx and fx.is_finite() and fx > 0:
        return (v.amount / fx).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return None


def load_daily_sales_costs(
    session: Session,
    *,
    source_account_ref: str,
    at: datetime | None = None,
    business_date: date | None = None,
    sku_keys=None,
    preserve_other_costs: bool = False,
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
    pricing_rule = ProductManagementService._sku_pricing_rule(effective_rule)
    rule_version = (
        effective_rule.version if effective_rule is not None else "sku-pricing-defaults-v1"
    )
    fx_date = (
        effective_rule.fx_date
        if effective_rule is not None and effective_rule.fx_date is not None
        else effective_at.date()
    )
    fx_source = (
        effective_rule.fx_source
        if effective_rule is not None and effective_rule.fx_source
        else "daily-sales-default-fx-6.6"
    )

    overrides = tuple(
        ProductManagementService._identity_override(item)
        for item in (getattr(effective_rule, "identity_wfs_overrides_json", None) or ())
    )
    tiers = tuple(
        ProductManagementService._fulfillment_rate(item)
        for item in (getattr(effective_rule, "wfs_fulfillment_rates_json", None) or ())
    )
    day = business_date or effective_at.astimezone(ZoneInfo("America/Los_Angeles")).date()
    wfs_fx = None
    if any(x.currency_code == "CNY" for x in overrides + tiers):
        wfs_fx = usd_cny_rate_for(load_usd_cny_rates(session), day)

    rows = (
        session.execute(
            text(
                "select i.id identity_id,i.mapping_status,i.updated_at identity_updated_at,"
                "p.sku main_product_sku,"
                "case when i.mapping_status='confirmed' then p.sku end product_sku,"
                "i.lingxing_sku_code identity_sku,c.lingxing_sku_code current_sku,"
                "coalesce(nullif(trim(c.owner_name),''),nullif(trim(c.owner_uid),'')) owner_ref,"
                "coalesce(b.purchase_cost_cny,c.purchase_cost_cny) purchase_cost_cny,"
                "c.product_gross_weight_g,c.package_length_cm,c.package_width_cm,c.package_height_cm,"
                "c.source_observed_at,coalesce(img.image_count,0) image_count "
                "from dwd_lingxing_sku_identity_index i "
                "left join products p on p.id=i.product_id and p.deleted_at is null "
                "left join dwd_lingxing_sku_product_info_current c on c.identity_id=i.id "
                "and c.source_account_ref=i.source_account_ref "
                "left join dws_sku_base_profile_current b on b.identity_id=i.id "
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
        common = set()
        if preserve_other_costs and sku_keys is None:
            common = {
                normalize_sku_key(row[k])
                for k in ("main_product_sku", "identity_sku", "current_sku")
            } - {None}
        if not (aliases or common):
            continue
        calculation = calculate_sku_pricing(
            purchase_cost_cny=row["purchase_cost_cny"],
            product_gross_weight_g=row["product_gross_weight_g"],
            dimensions_cm=(
                row["package_length_cm"],
                row["package_width_cm"],
                row["package_height_cm"],
            ),
            image_count=int(row["image_count"] or 0),
            rule=pricing_rule,
        )
        value = DailySalesCostResolution(
            owner_ref=row["owner_ref"],
            purchase_cost_unit_cny=calculation.purchase_cost_cny,
            first_leg_cost_unit_cny=calculation.first_leg_fee_cny,
            wfs_fee_unit_usd=_wfs_amount(calculation, identity_id, overrides, tiers, wfs_fx),
            storage_fee_unit_usd=calculation.daily_storage_fee_per_unit_usd,
            exchange_rate=pricing_rule.usd_cny_rate,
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
        if preserve_other_costs and sku_keys is None:
            for alias in common:
                if alias not in resolved:
                    resolved[alias] = replace(value, wfs_fee_unit_usd=None, standard_item=None)
            for alias in aliases:
                resolved[alias] = replace(
                    resolved[alias],
                    wfs_fee_unit_usd=value.wfs_fee_unit_usd,
                    standard_item=value.standard_item,
                )
        else:
            for alias in sorted(aliases):
                resolved.setdefault(alias, value)

    return resolved
