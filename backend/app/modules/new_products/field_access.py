"""Field-level permission filtering for new-product read payloads.

The permission keys below are the existing canonical keys used by the Daily
Sales / Order Profit field policy and by Product Management cost fields.  This
module only reuses those keys; it does not invent or widen any permission.

Rules applied (same fail-closed combination as the approved order-profit
field policy):

* ``field:sales:order-profit:gross-profit`` is required for profit and every
  profit formula input (ad spend, refund/sample amounts, cost components,
  total cost and the derived margin/ROI values).
* ``field:sales:order-profit:profit-margin`` is required *in addition to*
  ``gross-profit`` for margin and ROI.  A caller that only holds
  ``profit-margin`` therefore sees neither profit nor margin.
* Purchase-cost components reuse ``field:products:product-management:purchase-cost``
  and logistics components (first-leg / WFS / storage) reuse
  ``field:products:product-management:logistics-cost`` in addition to the
  gross-profit gate.  Whether those permissions should be used *instead of*
  gross-profit for these fields is an owner decision and is documented in the
  handoff; the unambiguous part (gross-profit hides all formula inputs) is
  enforced here.
* Sales amount and sales quantity remain visible.
* Risk evidence text (``system_risk_display.rules[].basis``) can embed financial
  numbers.  Consistent with the ``product_report_exports`` mapping
  (``risk_reasons`` / ``tracking_rule_reasons`` require the full RISK_EVIDENCE
  combination) it is redacted unless the caller holds all four field grants.

The redactor is pure: it returns new dict/list structures and never mutates the
caller's response payload.  Sorting and filter parameters are not part of this
module: the new-product read endpoints expose no financial sort/filter fields
(strict literals/extra=forbid reject unknown parameters).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

ORDER_PROFIT_GROSS_PROFIT_PERMISSION = "field:sales:order-profit:gross-profit"
ORDER_PROFIT_PROFIT_MARGIN_PERMISSION = "field:sales:order-profit:profit-margin"
PURCHASE_COST_PERMISSION = "field:products:product-management:purchase-cost"
LOGISTICS_COST_PERMISSION = "field:products:product-management:logistics-cost"

# Profit / margin values require the anti-inference combination.
_MARGIN_FIELDS = frozenset(
    {
        "roi",
        "gross_margin_pct",
        "gross_margin",
        "margin_pct",
        "profit_margin_pct",
        "gross_margin_rate",
        "margin_rate",
    }
)

# Profit and every profit-formula input: hidden unless gross-profit is granted.
_GROSS_PROFIT_FIELDS = frozenset(
    {
        "profit_usd",
        "profit_amount",
        "profit_value",
        "gross_profit_amount",
        "gross_profit",
        "gross_profit_currency_code",
        "b1_contribution_profit_usd",
        "order_profit",
        "order_profit_amount",
        "average_profit_per_order",
        "avg_profit_per_order",
        # advertising spend and derived advertising ratios
        "ad_spend_amount",
        "ad_spend_usd",
        "ad_total_spend_usd",
        "sp_ad_spend_usd",
        "sem_ad_spend_usd",
        "auto_ad_spend_usd",
        "manual_ad_spend_usd",
        "sem_ad_spend_amount",
        "total_ad_spend_amount",
        "ad_spend_30d_amount",
        "ad_spend_currency_code",
        "ad_spend_currency",
        "ad_spend_ratio_pct",
        "ad_total_spend_ratio_pct",
        "ad_share_pct",
        "ad_ratio",
        "ad_ratio_pct",
        "ad_spend_share_pct",
        "acos_pct",
        "ad_cpc_usd",
        "ad_cpa_usd",
        # refund / sample amounts (quantities such as returned_units stay visible)
        "refund_amount",
        "refund_amount_usd",
        "refund_loss_amount",
        "refund_loss_amount_usd",
        "sample_amount_usd",
        "sample_cost_amount",
        # aggregate cost and profit-derived totals
        "total_cost",
        "total_cost_amount",
        "total_cost_usd",
        "invested_usd",
        "commission_fee_amount",
        "commission_amount",
        "commission_rate",
        # other profit-formula cost components (shared with logistics sets)
        "storage_fee_total_amount",
        "storage_fee_unit_amount",
        "wfs_fee_total_amount",
        "wfs_fee_expected_total_amount",
        "wfs_fee_actual_total_amount",
        "wfs_fee_variance_amount",
        "wfs_fee_variance_rate",
        "wfs_fee_expected_unit_amount",
        "wfs_fee_unit_amount",
        "wfs_low_price_surcharge_amount",
    }
)

# Purchase-cost components: gross-profit AND the existing purchase-cost grant.
_PURCHASE_COST_FIELDS = frozenset(
    {
        "purchase_cost_total_usd",
        "purchase_cost_unit_cny",
        "purchase_cost_usd",
        "purchase_cost_amount",
        "purchase_unit_cny",
        "purchase_unit_cost",
        "purchase_unit_cost_usd",
    }
)

# Logistics-cost components: gross-profit AND the existing logistics-cost grant.
_LOGISTICS_COST_FIELDS = frozenset(
    {
        "first_leg_cost_total_usd",
        "first_leg_cost_unit_cny",
        "first_leg_cost_usd",
        "first_leg_cost_amount",
        "first_leg_unit_cny",
        "first_leg_fee_cny",
        "wfs_fulfillment_fee",
        "storage_fee_usd",
        "storage_fee_total_amount",
        "storage_fee_unit_amount",
        "wfs_fee_amount",
        "wfs_fee_currency_code",
        "wfs_fee_total_amount",
        "wfs_fee_expected_total_amount",
        "wfs_fee_actual_total_amount",
        "wfs_fee_variance_amount",
        "wfs_fee_variance_rate",
        "wfs_fee_expected_unit_amount",
        "wfs_fee_unit_amount",
        "wfs_low_price_surcharge_amount",
    }
)


@dataclass(frozen=True)
class FieldAccess:
    """Resolved field permissions for one caller."""

    can_view_gross_profit: bool = False
    can_view_profit_margin: bool = False
    can_view_purchase_cost: bool = False
    can_view_logistics_cost: bool = False

    @property
    def can_view_margin(self) -> bool:
        """Margin/ROI require BOTH gross-profit and profit-margin."""
        return self.can_view_gross_profit and self.can_view_profit_margin

    @property
    def can_view_risk_evidence(self) -> bool:
        """Same combination the product_report_exports risk-reason mapping uses."""
        return (
            self.can_view_gross_profit
            and self.can_view_profit_margin
            and self.can_view_purchase_cost
            and self.can_view_logistics_cost
        )

    @property
    def all_visible(self) -> bool:
        return self.can_view_risk_evidence

    @classmethod
    def from_permissions(cls, permissions: Iterable[str]) -> FieldAccess:
        values = frozenset(permissions)
        star = "*" in values

        def allowed(key: str) -> bool:
            return star or key in values

        return cls(
            can_view_gross_profit=allowed(ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
            can_view_profit_margin=allowed(ORDER_PROFIT_PROFIT_MARGIN_PERMISSION),
            can_view_purchase_cost=allowed(PURCHASE_COST_PERMISSION),
            can_view_logistics_cost=allowed(LOGISTICS_COST_PERMISSION),
        )


def field_access_for(principal: object) -> FieldAccess:
    return FieldAccess.from_permissions(getattr(principal, "permissions", ()) or ())


class ScopedAccounts(frozenset):
    """Source-account scope that also carries the caller's field access.

    ``require_new_product_scope`` returns this subclass.  Response builders can
    therefore apply the same field filter for the JSON endpoints *and* for the
    shared product_report_exports reader without changing any out-of-scope
    module: both callers pass the dependency result through as ``accounts``.
    Plain ``frozenset`` values (tests, internal callers) have no field context
    and keep the legacy pre-field-permission behaviour.
    """

    field_access: FieldAccess

    def __new__(cls, values: Iterable[str], field_access: FieldAccess):
        instance = super().__new__(cls, values)
        instance.field_access = field_access
        return instance


def field_access_of(accounts: object) -> FieldAccess | None:
    access = getattr(accounts, "field_access", None)
    return access if isinstance(access, FieldAccess) else None


def _redact_risk_display(display: dict[str, Any], access: FieldAccess) -> dict[str, Any]:
    """Hide numeric financial evidence in system risk reasons.

    ``basis`` strings embed values such as ``累计利润率 8.5%`` / ``累计广告费 $12``.
    The approved export mapping gates the whole ``risk_reasons`` text on all four
    field permissions; a caller lacking any of them sees an unverified rule
    without the numeric evidence instead of the value.
    """
    rules = display.get("rules")
    if not isinstance(rules, list) or access.can_view_risk_evidence:
        return display
    out_rules = []
    for rule in rules:
        if not isinstance(rule, dict):
            out_rules.append(rule)
            continue
        item = dict(rule)
        if item.get("status") in ("hit", "clear"):
            item["status"] = "unverified"
            item["basis"] = "字段权限不足，未返回财务依据"
            item["cutoff_la"] = None
        out_rules.append(item)
    out = dict(display)
    out["rules"] = out_rules
    return out


def redact_payload(value: Any, access: FieldAccess | None) -> Any:
    """Return a field-permission-filtered copy of a read payload.

    ``access is None`` means no ScopedAccounts field context (internal callers /
    legacy tests) and leaves the payload unchanged.
    """
    if access is None or access.all_visible:
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key == "system_risk_display" and isinstance(item, dict):
                out[key] = _redact_risk_display(item, access)
                continue
            if key in _MARGIN_FIELDS and not access.can_view_margin:
                out[key] = None
                continue
            if key in _PURCHASE_COST_FIELDS and not (
                access.can_view_gross_profit and access.can_view_purchase_cost
            ):
                out[key] = None
                continue
            if key in _LOGISTICS_COST_FIELDS and not (
                access.can_view_gross_profit and access.can_view_logistics_cost
            ):
                out[key] = None
                continue
            if key in _GROSS_PROFIT_FIELDS and not access.can_view_gross_profit:
                out[key] = None
                continue
            out[key] = redact_payload(item, access)
        return out
    if isinstance(value, list):
        return [redact_payload(item, access) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_payload(item, access) for item in value)
    return value


def redact_list_page(data: dict[str, Any], access: FieldAccess | None) -> dict[str, Any]:
    return redact_payload(data, access)


def redact_detail(data: dict[str, Any], access: FieldAccess | None) -> dict[str, Any]:
    return redact_payload(data, access)


def redact_score(data: dict[str, Any], access: FieldAccess | None) -> dict[str, Any]:
    return redact_payload(data, access)
