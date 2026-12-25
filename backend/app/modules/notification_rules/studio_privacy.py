"""Only controlled references cross the outbox boundary. Render at dispatch."""

import hashlib
import json
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from app.modules.iam.rbac_repository import RbacRepository

from .studio_sources import DATA, TASK, TOKEN

TITLE = "系统通知 V2"
TRIAL = "【试发】这是一条示例通知，请登录系统查看。"
GENERIC = "请登录系统查看通知。"
# Per-source inventory frozen at review. Unknown aliases and new metrics fail closed.
INVENTORY = {
    "pmc_purchase_board": frozenset(
        "overdue_days stage_code wfs_not_ready quantity_total quantity_allocated "
        "quantity_received remaining_quantity threshold_days purchase_cycle_days "
        "sku_cycle_days sku_cycle_unstable approval_cycle_days amount_allocated "
        "unit_price progress_percent".split()
    ),
    "data_center_task_center": frozenset(
        "status interface_key elapsed work_items_total work_items_failed "
        "work_items_succeeded records_seen records_written trigger_type".split()
    ),
    "products_listing_management": frozenset(
        "wfs_available_quantity inbound_quantity sales_7d available_quantity "
        "sales_14d sales_30d average_rating review_count strike_price_amount "
        "sale_price_amount ad_spend_30d_amount lifecycle_status product_grade "
        "buybox_status is_hijacked fulfillment_type_name".split()
    ),
    "sales_daily_sales": frozenset(
        "sales_amount order_count sales_qty return_qty gross_sales_qty "
        "gross_order_count wfs_available_quantity average_price sample_qty "
        "sample_amount refund_amount return_rate_30d ad_spend_amount "
        "sem_ad_spend_amount total_ad_spend_amount ad_ratio wfs_fee_total_amount "
        "wfs_low_price_surcharge_amount wfs_fee_unit_amount commission_fee_amount "
        "purchase_cost_total_usd purchase_cost_unit_cny first_leg_cost_total_usd "
        "first_leg_cost_unit_cny storage_fee_total_amount storage_fee_unit_amount "
        "gross_profit_amount gross_margin roi cost_status".split()
    ),
    "sales_order_profit": frozenset(
        "gross_profit_amount sales_amount refund_amount sales_qty order_count "
        "return_qty store_count item_count average_price ad_spend_amount "
        "sem_ad_spend_amount total_ad_spend_amount ad_ratio wfs_fee_total_amount "
        "wfs_low_price_surcharge_amount commission_fee_amount "
        "purchase_cost_total_usd first_leg_cost_total_usd "
        "storage_fee_total_amount total_cost_amount average_profit_per_order "
        "gross_margin roi cost_status".split()
    ),
    "warehouse_wfs_fee_alert": frozenset("status lingxing_rows report_rows row_gap".split()),
    "products_product_management": frozenset(
        "calculation_status suggested_price_usd minimum_price_usd "
        "wfs_fulfillment_fee_usd estimated_storage_fee_usd clearance_price_usd "
        "package_volume_cuft first_leg_fee_cny daily_storage_fee_per_unit_usd "
        "product_grade".split()
    ),
    "warehouse_inventory_alert": frozenset(
        "wfs_available_quantity inbound_quantity sales_7d available_quantity "
        "sales_14d sales_30d average_rating review_count strike_price_amount "
        "sale_price_amount ad_spend_30d_amount lifecycle_status product_grade "
        "buybox_status is_hijacked fulfillment_type_name".split()
    ),
    "ads_sem_campaigns": frozenset("impressions clicks ad_spend sales ctr roas".split()),
    "sales_review_accelerator": frozenset("reviews_collected status".split()),
    "products_new_product_analysis": frozenset(
        "score sales_units sales_orders sales_amount_usd ad_spend_usd ad_clicks "
        "ad_spend_ratio_pct acos_pct profit_usd profit_margin_pct roi "
        "returned_units return_rate_units_pct".split()
    ),
    "products_launch_tracking": frozenset(
        "wfs_available_qty purchase_suggested_qty purchase_approved_qty "
        "cumulative_sales_units cumulative_sales_orders "
        "cumulative_sales_amount_usd cumulative_ad_spend_usd cumulative_ad_clicks "
        "cumulative_profit_usd cumulative_roi cumulative_profit_margin_pct "
        "returned_units return_rate_units_pct final_result".split()
    ),
}
PUBLIC = frozenset(
    (
        "overdue_days stage_code wfs_not_ready quantity_total quantity_allocated "
        "quantity_received "
        "remaining_quantity threshold_days purchase_cycle_days sku_cycle_days "
        "sku_cycle_unstable approval_cycle_days progress_percent "
        "status elapsed work_items_total work_items_failed work_items_succeeded "
        "records_seen records_written trigger_type "
        "wfs_available_quantity inbound_quantity sales_7d available_quantity "
        "sales_14d sales_30d average_rating review_count "
        "lifecycle_status product_grade buybox_status is_hijacked "
        "fulfillment_type_name order_count sales_qty return_qty gross_sales_qty "
        "gross_order_count sample_qty return_rate_30d store_count item_count "
        "lingxing_rows report_rows row_gap package_volume_cuft "
        "reviews_collected sales_units sales_orders returned_units "
        "return_rate_units_pct wfs_available_qty purchase_suggested_qty "
        "purchase_approved_qty cumulative_sales_units cumulative_sales_orders"
    ).split()
)
GROSS = "field:sales:order-profit:gross-profit"
MARGIN = "field:sales:order-profit:profit-margin"
FIELDS = {
    ("sales_order_profit", "gross_profit_amount"): {GROSS},
    ("sales_order_profit", "gross_margin"): {GROSS, MARGIN},
}
GROUP = {(TASK, "status")}


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, ensure_ascii=True).encode()
    ).hexdigest()


def identity(db, target):
    if not target.startswith("ou_"):
        return None
    matches = db.execute(
        text("""SELECT id,is_active,is_super_admin FROM app_users WHERE feishu_open_id=:target"""),
        dict(target=target),
    ).all()
    return matches[0] if len(matches) == 1 and matches[0][1] else None


def permissions(db, target, page, row):
    user = identity(db, target)
    if not user:
        return None
    uid, _, admin = user
    if admin:
        return uid, {"*"}
    repo = RbacRepository(db)
    grants = repo.permissions_for_roles(repo.user_role_keys(uid))
    module, _, slug = page.partition("_")
    if page == TASK:
        module, slug = "data-center", "task-center"
    if page == "ads_sem_campaigns" or f"page:{module}:{slug.replace('_', '-')}:view" not in grants:
        return None
    for kind, column in (
        ("source_account", "origin"),
        ("store", "store_id"),
        ("owner", "owner_uid"),
        ("sku", "local_sku"),
    ):
        if page == TASK and kind != "source_account":
            continue
        values = repo.resolve_user_data_scope(user_id=uid, scope_type=kind)
        if kind in ("owner", "sku") and not values:
            # No applicable mapping cannot establish row access.
            return None
        val = row.get(column)
        if "*" not in values and (val is None or str(val).strip() not in values):
            return None
    return uid, grants


def visible(page, key, grants):
    if key not in INVENTORY.get(page, ()):
        return False
    required = FIELDS.get((page, key))
    return "*" in grants or key in PUBLIC or bool(required and required <= grants)


def authorize(db, spec, row, target):
    conditions = {c.key for c in spec.conditions}
    if target.startswith(("oc_", "webhook:")):
        approved = set(spec.groupFields or ())
        if approved and approved <= PUBLIC and conditions and conditions <= approved:
            return "channel", approved
        if spec.scope == "all" and conditions and all((spec.k, k) in GROUP for k in conditions):
            return "group", set()
        return None
    access = permissions(db, target, spec.k, row)
    if not access or not all(visible(spec.k, k, access[1]) for k in conditions):
        return None
    return access


def reference(spec, row, target, uid):
    return fingerprint(
        [
            spec.model_dump(exclude={"groupFields"} if spec.groupFields is None else set()),
            target,
            uid,
            {k: v for k, v in row.items() if k not in {"matched", "notified_at", "observed_at"}},
        ]
    )


def message(spec, row, access):
    uid, grants = access
    if uid == "group":
        return GENERIC
    fields = DATA[spec.k]
    tokens = set(TOKEN.findall(spec.body))
    keys = (
        spec.messageFields if spec.messageFields is not None else [c.key for c in spec.conditions]
    )
    entries = []
    for key, field in fields.items():
        if (key not in keys and field.label not in tokens) or not visible(spec.k, key, grants):
            continue
        value = row.get(key)
        raw = str(value).lower() if isinstance(value, bool) else str(value)
        display = field.choices.get(raw)
        if not display:
            try:
                number = Decimal(raw)
                if not number.is_finite() or len(raw) > 48:
                    continue
                display = raw
            except InvalidOperation:
                continue
        entries.append(field.label + "：" + display + field.unit)
    return "，".join(entries) or GENERIC


def safe_config(spec):
    """Check template literals again before delivering any current or legacy rule."""
    import re

    labels = TOKEN.sub("", spec.body)
    literals = spec.name + " " + labels
    if spec.groupFields and not set(spec.groupFields) <= PUBLIC:
        return False
    return (
        spec.k in INVENTORY
        and set(DATA[spec.k]) == INVENTORY[spec.k]
        and not re.search(
            r"(?i)https?://|www\.|[{}]|[¥$￥]|\d+\.\d+|(?:利润|金额|成本|佣金|消耗|负责人)\s*[:：=]",
            literals,
        )
    )
