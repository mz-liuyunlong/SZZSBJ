"""Approval read payload field-permission gate.

The approval workspace never grants a cost or profit field by itself.  It
reuses the existing field permission keys and the existing fail-closed rules:

- purchase cost: ``field:products:product-management:purchase-cost`` (or the
  existing legacy ``products:cost:read`` grant);
- logistics cost: ``field:products:product-management:logistics-cost`` (or
  the same legacy grant);
- gross-profit formula fields: ``field:sales:order-profit:gross-profit``;
- margin / ROI: gross-profit **and**
  ``field:sales:order-profit:profit-margin`` (same pair rule as
  ``data_pages.field_access``);
- derived prices (suggested / minimum / clearance / fixed cost) and combined
  inventory cost: both purchase-cost and logistics-cost, matching
  ``product_management.field_access``.

No new permission key is introduced here.  Superadmins (``*``) pass every
``has_permission`` check through ``app.core.permissions.has_permission``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.auth import Principal
from app.core.permissions import has_permission

PURCHASE_COST_PERMISSION = "field:products:product-management:purchase-cost"
LOGISTICS_COST_PERMISSION = "field:products:product-management:logistics-cost"
LEGACY_COST_PERMISSION = "products:cost:read"
GROSS_PROFIT_PERMISSION = "field:sales:order-profit:gross-profit"
PROFIT_MARGIN_PERMISSION = "field:sales:order-profit:profit-margin"


@dataclass(frozen=True)
class ApprovalFieldAccess:
    purchase_cost: bool
    logistics_cost: bool
    gross_profit: bool
    profit_margin: bool

    @property
    def combined_cost(self) -> bool:
        return self.purchase_cost and self.logistics_cost


def approval_field_access(principal: Principal) -> ApprovalFieldAccess:
    """Resolve the field permissions an approval caller actually holds."""
    legacy = has_permission(principal, LEGACY_COST_PERMISSION)
    gross_profit = has_permission(principal, GROSS_PROFIT_PERMISSION)
    return ApprovalFieldAccess(
        purchase_cost=legacy or has_permission(principal, PURCHASE_COST_PERMISSION),
        logistics_cost=legacy or has_permission(principal, LOGISTICS_COST_PERMISSION),
        gross_profit=gross_profit,
        profit_margin=gross_profit and has_permission(principal, PROFIT_MARGIN_PERMISSION),
    )


def _norm(key: object) -> str:
    return str(key).replace("_", "").lower()


_PURCHASE_COST_KEYS = frozenset(
    {
        "purchasecostcny",
        "purchaseunitcostcny",
        "unitpurchasecostcny",
        "purchasecost",
        "purchasecosttotalusd",
        "purchasecostunitcny",
    }
)
_LOGISTICS_COST_KEYS = frozenset(
    {
        "wfsfeeamount",
        "wfsfeecurrencycode",
        "wfsfulfillmentfee",
        "wfsfulfillmentfeecny",
        "wfsfulfillmentfeeusd",
        "wfsfulfillmentfeecurrencycode",
        "wfsdailystoragefee",
        "wfsdailystoragefeecurrencycode",
        "wfsbasefeeusd",
        "firstlegfeecny",
        "firstlegfeecurrencycode",
        "firstlegcostperkgcny",
        "firstlegcosttotalusd",
        "firstlegcostestimatedtotalusd",
        "firstlegcostactualtotalusd",
        "unitfirstlegcost",
        "unitfirstlegcurrencycode",
        "storagefeeusd",
        "storagefeecurrencycode",
        "storagefeetotalamount",
        "wfsfeetotalamount",
        "wfsfeeactualtotalamount",
        "wfsfeeexpectedtotalamount",
        "wfslowpricesurchargeamount",
    }
)
_MARGIN_KEYS = frozenset(
    {
        "grossmarginpct",
        "marginpct",
        "roi",
        "grossmargin",
        "profitmarginpct",
        "profitmargin",
        "suggestedroi",
        "suggestedgrossmarginrate",
        "adsharepct",
        "profitmargin30pct",
        "unitgrossmarginusd",
    }
)
_GROSS_PROFIT_KEYS = frozenset(
    {
        "profitusd",
        "investedusd",
        "adspendusd",
        "adrevenueusd",
        "adsalesusd",
        "adclicks",
        "adorders",
        "acospct",
        "acos",
        "adspend",
        "adsales",
        "spadspendusd",
        "semadspendusd",
        "adspend30damount",
        "profit30",
        "adspend30",
        "adsales30",
        "acos30pct",
    }
)
_DERIVED_PRICE_KEYS = frozenset(
    {
        "suggestedpriceusd",
        "minimumpricedusd",
        "clearancepriceusd",
        "suggestedprice",
        "minimumpriced",
        "clearanceprice",
        "fixedcostusd",
        "fixedcost",
    }
)
_COMBINED_COST_KEYS = frozenset(
    {
        "inventorycostusd",
        "inventoryunitcostusd",
        "capitalpurchasefirstlegusd",
        "unitinventorycostusd",
        "unitfullsalecostusd",
        "fullsaleunitcostusd",
        "capitalatcostusd",
        "totalcostamount",
        "totalcostusd",
        "totalcost",
    }
)


def _allowed(key: object, access: ApprovalFieldAccess, parent: object = None) -> bool:
    normalized = _norm(key)
    if (
        normalized in ("amount", "currencycode")
        and isinstance(parent, dict)
        and "purchase_kind" in parent
    ):
        # purchase_details.amount is purchase cost x requested quantity.
        return access.purchase_cost
    if normalized in _PURCHASE_COST_KEYS:
        return access.purchase_cost
    if normalized in _LOGISTICS_COST_KEYS:
        return access.logistics_cost
    if normalized in _MARGIN_KEYS:
        return access.profit_margin
    if normalized in _GROSS_PROFIT_KEYS:
        return access.gross_profit
    if normalized in _DERIVED_PRICE_KEYS:
        return access.combined_cost
    if normalized in _COMBINED_COST_KEYS:
        return access.combined_cost
    return True


def redact_sensitive_fields(value: Any, access: ApprovalFieldAccess) -> Any:
    """Return a deep copy with cost/profit field values nulled when not permitted."""
    if isinstance(value, dict):
        return {
            key: (
                None if not _allowed(key, access, value) else redact_sensitive_fields(item, access)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive_fields(item, access) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_fields(item, access) for item in value)
    return value
