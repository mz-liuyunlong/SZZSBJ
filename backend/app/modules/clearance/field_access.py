"""Field-level permission redaction for the WFS Clearance Center read APIs.

The only field permission keys reused here are the existing canonical Daily
Sales / Order Profit keys; no new permission key is introduced:

* ``field:sales:order-profit:gross-profit`` gates profit and every profit
  formula input (ad spend, refund, cost components, total cost and the
  derived margin/ROI/prices).
* ``field:sales:order-profit:profit-margin`` is required *in addition to*
  ``gross-profit`` for margin/ROI.  A caller that only holds
  ``profit-margin`` therefore sees neither profit nor margin.
* Sales amount / sales quantity stay visible.

Redaction happens on the server before serialization and never mutates the
caller's payload.  It covers the list, detail, rule evidence, application
list/detail, nested JSON and the aggregated ``risk_summary`` total.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

ORDER_PROFIT_GROSS_PROFIT_PERMISSION = "field:sales:order-profit:gross-profit"
ORDER_PROFIT_PROFIT_MARGIN_PERMISSION = "field:sales:order-profit:profit-margin"

# Margin / ROI need BOTH gross-profit and profit-margin (fail closed).
MARGIN_FIELDS = frozenset(
    {
        "margin_7d_percent",
        "margin_14d_percent",
        "margin_30d_percent",
        "unit_margin_usd",
        "unit_gross_margin_usd",
        "snapshot_unit_margin_usd",
        "gross_margin",
        "gross_margin_pct",
        "profit_margin",
        "profit_margin_pct",
        "roi",
    }
)

# Profit plus every profit formula input / cost-derived amount.  Hidden
# unless the caller holds field:sales:order-profit:gross-profit.
GROSS_PROFIT_FIELDS = frozenset(
    {
        # profit values
        "profit_7d_usd",
        "profit_14d_usd",
        "profit_30d_usd",
        "profit_amount",
        "gross_profit_amount",
        # advertising spend and derived advertising ratios
        "ad_spend_7d_usd",
        "ad_spend_14d_usd",
        "ad_spend_30d_usd",
        "ad_spend_amount",
        "ad_ratio_7d_percent",
        "ad_ratio_14d_percent",
        "ad_ratio_30d_percent",
        "ad_ratio_7d",
        "ad_ratio_30d",
        "difference_percentage_points",
        # inventory capital and unit cost components
        "capital_at_cost_usd",
        "capital_purchase_first_leg_usd",
        "inventory_cost_usd",
        "unit_inventory_cost_usd",
        "inventory_unit_cost_usd",
        "unit_full_sale_cost_usd",
        "full_sale_unit_cost_usd",
        "purchase_unit_cost_usd",
        "first_leg_unit_cost_usd",
        "wfs_fee_unit_usd",
        "storage_fee_allocated_unit_usd",
        "daily_storage_unit_fee_usd",
        "store_commission_rate",
        "commission_unit_usd",
        "known_sale_unit_cost_ex_storage_usd",
        "estimated_holding_cost30_usd",
        # derived price / application-time cost snapshots
        "suggested_floor_price_usd",
        "rule_floor_price_usd",
        "target_inventory_cost_usd",
        "v44_current_target_cost_usd",
        # aggregated totals
        "risk_inventory_cost_usd",
    }
)

# Rule codes whose actual_value is a financial amount.  The evidence payload
# is otherwise small factual numbers (units, days, ratings) that stay visible.
_GROSS_RULE_CODES = frozenset(
    {"loss_7d_14d", "ad_ratio_rising", "inventory_capital", "holding_cost_30d"}
)
_MARGIN_RULE_CODES = frozenset({"margin_30d"})

_FINANCIAL_SIGNAL_KINDS = frozenset({"profit", "advertising"})
_FINANCIAL_REASON_MARKERS = ("利润率", "亏损", "广告费占比", "库存资金占用", "持有费用")
_FINANCIAL_EXPLANATION = "字段权限不足，未返回财务依据"


@dataclass(frozen=True)
class ClearanceFieldAccess:
    """Resolved field permissions for one clearance caller."""

    can_view_gross_profit: bool = False
    can_view_profit_margin: bool = False

    @property
    def can_view_margin(self) -> bool:
        """Margin and ROI require BOTH gross-profit and profit-margin."""
        return self.can_view_gross_profit and self.can_view_profit_margin

    @classmethod
    def from_permissions(cls, permissions: Iterable[str]) -> ClearanceFieldAccess:
        values = frozenset(permissions)
        star = "*" in values

        def allowed(key: str) -> bool:
            return star or key in values

        return cls(
            can_view_gross_profit=allowed(ORDER_PROFIT_GROSS_PROFIT_PERMISSION),
            can_view_profit_margin=allowed(ORDER_PROFIT_PROFIT_MARGIN_PERMISSION),
        )


def field_access_for(principal: object) -> ClearanceFieldAccess:
    permissions = getattr(principal, "permissions", ()) or ()
    return ClearanceFieldAccess.from_permissions(permissions)


def _is_financial_text(text: object) -> bool:
    return isinstance(text, str) and any(marker in text for marker in _FINANCIAL_REASON_MARKERS)


def _redact_signal_list(signals: list, access: ClearanceFieldAccess) -> list:
    if access.can_view_gross_profit and access.can_view_margin:
        return list(signals)
    result: list = []
    for signal in signals:
        kind = signal.get("kind") if isinstance(signal, dict) else None
        if kind in _FINANCIAL_SIGNAL_KINDS and not access.can_view_gross_profit:
            continue
        reason = signal.get("reason") if isinstance(signal, dict) else signal
        if not access.can_view_margin and isinstance(reason, str) and "利润率" in reason:
            continue
        if _is_financial_text(reason) and not access.can_view_gross_profit:
            continue
        result.append(signal)
    return result


def _redact_reason_list(reasons: list, access: ClearanceFieldAccess) -> list:
    if access.can_view_gross_profit:
        return list(reasons)
    return [reason for reason in reasons if not _is_financial_text(reason)]


def _redact_rule_hit(hit: Any, access: ClearanceFieldAccess) -> Any:
    if not isinstance(hit, dict):
        return hit
    out = _redact_payload(hit, access)
    code = str(hit.get("code") or "")
    hidden = (code in _MARGIN_RULE_CODES and not access.can_view_margin) or (
        code in _GROSS_RULE_CODES and not access.can_view_gross_profit
    )
    if code.startswith("evaluator_signal_") and not access.can_view_gross_profit:
        hidden = True
    if hidden:
        out = dict(out)
        out["actual_value"] = None
        out["status"] = "insufficient"
        out["explanation"] = _FINANCIAL_EXPLANATION
    return out


def _redact_payload(value: Any, access: ClearanceFieldAccess) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key in MARGIN_FIELDS:
                if not access.can_view_margin:
                    result[key] = None
                    continue
            elif key in GROSS_PROFIT_FIELDS:
                if not access.can_view_gross_profit:
                    result[key] = None
                    continue
            if key == "rule_hits" and isinstance(item, list):
                result[key] = [_redact_rule_hit(hit, access) for hit in item]
                continue
            if key == "signals" and isinstance(item, list):
                result[key] = _redact_signal_list(item, access)
                continue
            if key in ("reasons", "evaluator_reasons", "priority_reasons") and isinstance(
                item, list
            ):
                result[key] = _redact_reason_list(item, access)
                continue
            result[key] = _redact_payload(item, access)
        return result
    if isinstance(value, list):
        return [_redact_payload(item, access) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_payload(item, access) for item in value)
    return value


def redact_listing_page(data: dict[str, Any], access: ClearanceFieldAccess) -> dict[str, Any]:
    """Redact a GET /api/clearance/listings page before JSON serialization."""
    return _redact_payload(data, access)


def redact_listing_snapshot(
    snapshot: dict[str, Any], access: ClearanceFieldAccess
) -> dict[str, Any]:
    """Redact one GET /api/clearance/listing snapshot (detail + rule evidence)."""
    return _redact_payload(snapshot, access)


def redact_application_list(data: dict[str, Any], access: ClearanceFieldAccess) -> dict[str, Any]:
    """Redact GET /api/clearance/applications (live-enriched target cost fields)."""
    return _redact_payload(data, access)


def redact_application_detail(data: dict[str, Any], access: ClearanceFieldAccess) -> dict[str, Any]:
    """Redact GET /api/clearance/applications/{id} incl. current + saved suggestion."""
    return _redact_payload(data, access)


def redact_filter_options(data: dict[str, Any], access: ClearanceFieldAccess) -> dict[str, Any]:
    """Filter options carry only store/owner/risk labels; no hidden value exists."""
    return _redact_payload(data, access)
