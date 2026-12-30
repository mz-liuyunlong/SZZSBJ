"""Field projections from existing authoritative list DTOs. No score or business mutations."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Decimal

from .export_core import LA, first, identity, items, joined, num, obj, stamp

RISK_NAMES = {
    "high": "高风险",
    "medium": "中风险",
    "low": "低风险",
    "unknown": "待评估",
    "none": "无风险",
}
APP_STATUS = {
    "pending": "待审批",
    "supplement": "待补资料",
    "ready": "待执行",
    "running": "执行中",
    "paused": "已暂停",
    "done": "已完成",
    "rejected": "已驳回",
    "cancelled": "已撤回",
    "stock_closed": "库存归零关闭",
}
PURCHASE_STATUS = {"submitted": "采购审批中", "approved": "采购已批准", "rejected": "采购已驳回"}
REVIEW_STATUS = {
    "submitted": "复核审批中",
    "info_required": "待补资料",
    "approved": "复核已批准",
    "rejected": "复核已驳回",
}


def np_base(row):
    listing = obj(row.get("listing"))
    f = obj(row.get("facts"))
    return dict(
        image=listing.get("picture_url"),
        item=listing.get("item_id"),
        name=first(listing.get("local_name"), listing.get("title")),
        sku=listing.get("local_sku"),
        msku=listing.get("msku"),
        store=first(listing.get("store_name"), listing.get("store_id")),
        owner=listing.get("owner_name"),
        wfs=listing.get("wfs_available_quantity"),
        first_wfs=first(
            f.get("first_wfs_available_date_la"), listing.get("first_wfs_available_date_la")
        ),
        suggested=first(row.get("purchase_suggested_qty"), row.get("suggested_qty")),
        requested=row.get("requested_qty"),
        approved=row.get("approved_qty"),
        purchase_status=PURCHASE_STATUS.get(row.get("purchase_status"), row.get("purchase_status")),
        purchase_reason=row.get("purchase_reason"),
        purchase_store=first(
            row.get("approved_purchase_store_name"), row.get("approved_purchase_store_id")
        ),
        purchase_review=row.get("purchase_review_reason"),
        purchase_reviewer=row.get("purchase_reviewed_by"),
        purchase_reviewed_at=stamp(row.get("purchase_reviewed_at")),
    )


def performance(row, weights):
    from app.modules.new_products.performance_list_scope import flow_status

    base = np_base(row)
    f = obj(row.get("facts"))
    ev = obj(row.get("evaluation"))
    dims = obj(ev.get("dimensions"))
    state = row.get("evaluation_status")
    dec = obj(row.get("evaluation_decision"))
    failed = obj(row.get("failed_assessment_info"))
    confirm = obj(row.get("evaluation_grade_confirmation"))
    risk = obj(row.get("system_risk_display"))
    hit = [r for r in items(risk.get("rules")) if isinstance(r, dict) and r.get("status") == "hit"]
    has_start = bool(base["first_wfs"] or obj(row.get("listing")).get("launch_date_cn"))
    frozen = ev.get("observation_state") == "frozen" or first(
        row.get("tracking_final_result"), row.get("tracking_decision")
    ) in ("打品成功", "打品失败")
    values = {k: num(dims.get(k)) for k in ("speed", "ad", "profit", "trust")}
    if not has_start and not frozen:
        values = dict.fromkeys(values)
    active = {
        k: num(weights.get(k))
        for k, v in values.items()
        if v is not None and num(weights.get(k)) is not None and num(weights.get(k)) > 0
    }
    coverage = sum(active.values(), Decimal(0)) if active else None
    points = sum((values[k] * w for k, w in active.items()), Decimal(0)) if active else None
    automatic = points / coverage if coverage and points is not None else None
    if frozen:
        points = num(f.get("automatic_weighted_points"))
        coverage = num(f.get("automatic_covered_weight_pct"))
        automatic = (
            points * 100 / coverage if points is not None and coverage and coverage > 0 else None
        )
        weighted = points
    else:
        weighted = points / 100 if points is not None else None
    flow = (
        flow_status(
            state,
            row.get("purchase_status"),
            row.get("evaluation_review_status"),
            bool(row.get("evaluation_recheck_required")),
            first_wfs=base["first_wfs"],
        )
        if state
        else None
    )
    market_visible = not ((state == "测评中" or not has_start) and not frozen)
    return {
        **base,
        "site_url": joined(row.get("_export_site_links", [])),
        "days": f.get("elapsed_days"),
        "qty7": f.get("orders_7d"),
        "first_order": f.get("first_order_date"),
        "automatic": automatic.quantize(Decimal(".01")) if automatic is not None else None,
        "speed": values["speed"],
        "ad": values["ad"],
        "profit_score": values["profit"],
        "trust": values["trust"],
        "weight": coverage,
        "points": weighted,
        "market": first(dims.get("market"), f.get("market_score")) if market_visible else None,
        "market_reason": row.get("market_reason"),
        "competitors": joined(items(row.get("market_competitor_ids"))),
        "total": ev.get("total") if state != "测评中" and (has_start or frozen) else None,
        "grade": ev.get("grade") if state != "测评中" and (has_start or frozen) else None,
        "risk_rules": joined(first(r.get("name"), r.get("code")) for r in hit),
        "risk_reasons": joined(
            joined([r.get("name"), r.get("basis"), r.get("limit")]) for r in hit
        ),
        "grade_confirmation": {"pending": "待等级确认", "confirmed": "已确认"}.get(
            confirm.get("status")
        ),
        "flow_status": flow,
        "evaluation_status": state,
        "decision": {"passed": "测评通过", "failed": "测评未通过"}.get(dec.get("decision")),
        "confirmed_at": stamp(dec.get("confirmed_at")),
        "failed_kind": {
            "risk_limit": "风险限制",
            "grade_limit": "评级限制",
            "manual_decision": "人工判定",
        }.get(failed.get("reason_kind"))
        if dec.get("decision") == "failed"
        else None,
        "failed_reason": dec.get("reason") if dec.get("decision") == "failed" else None,
        "review_status": REVIEW_STATUS.get(
            row.get("evaluation_review_status"), row.get("evaluation_review_status")
        ),
        "review_request": failed.get("review_request_reason"),
        "review_opinion": failed.get("review_decision_reason"),
        "review_reason_type": failed.get("review_reason_type"),
        "remark": obj(row.get("performance_remark")).get("remark"),
    }


def tracking(row, period):
    base = np_base(row)
    metrics = obj(row.get("tracking_period"))
    if metrics.get("days") != period:
        metrics = {}
    f = obj(row.get("facts"))
    analysis = obj(first(row.get("trackingRuleAnalysis"), row.get("tracking_rule_analysis")))
    raw = first(analysis.get("triggeredRules"), analysis.get("triggered_rules"))
    rules = [r for r in items(raw) if isinstance(r, dict)]
    advice = first(
        analysis.get("recommendation"),
        analysis.get("systemRecommendation"),
        analysis.get("system_recommendation"),
    )
    advice = {
        "success": "建议打品成功",
        "consider_success": "建议打品成功",
        "observe": "建议继续观察",
        "continue_observe": "建议继续观察",
        "optimize": "建议优化经营",
        "optimize_operation": "建议优化经营",
        "review_fail": "建议复核失败",
        "review_failure": "建议复核失败",
    }.get(advice, advice)
    result = first(
        row.get("tracking_page_decision"),
        row.get("tracking_final_result"),
        row.get("tracking_decision"),
    )
    replen = obj(row.get("_export_replenishment"))
    return {
        **base,
        "initial_grade": row.get("tracking_initial_grade"),
        "tracking_start": row.get("tracking_start_date", base["first_wfs"]),
        "listing_days": row.get("tracking_listing_days"),
        "tracking_stage": first(
            row.get("tracking_status"),
            row.get("tracking_start_status"),
            ("已开售 · 待人工判定" if base["first_wfs"] else "等待开售")
            if result in ("未判定", "等待开售", None)
            else None,
        ),
        "period": period,
        "sales": metrics.get("sales_qty"),
        "margin": metrics.get("gross_margin_pct"),
        "elapsed": metrics.get("elapsed"),
        "acos": f.get("acos_pct"),
        "tracking_advice": advice if isinstance(raw, list) else None,
        "tracking_rules": joined(
            first(r.get("title"), r.get("name"), r.get("ruleName"), r.get("rule_name"))
            for r in rules
        ),
        "tracking_rule_reasons": joined(
            first(r.get("explanation"), r.get("reason"), r.get("description"), r.get("detail"))
            for r in rules
        ),
        "tracking_result": result,
        "tracking_reason": row.get("tracking_reason"),
        "tracking_actor": row.get("_export_tracking_actor"),
        "tracking_at": stamp(row.get("_export_tracking_at")),
        "replenishment_status": PURCHASE_STATUS.get(replen.get("status"), replen.get("status")),
        "replenishment_requested": replen.get("requested_qty"),
        "replenishment_reason": replen.get("reason"),
        "replenishment_approved": replen.get("approved_qty"),
        "replenishment_store": replen.get("store"),
        "replenishment_review": replen.get("review_reason"),
    }


def sku_rows(row):
    listings = items(row.get("listings"))
    progress = {
        "in_progress": "推进中",
        "completed": "已完成",
        "paused": "暂停推进",
        "terminated": "终止推进",
    }
    sku_site = next(
        (
            x
            for x in items(row.get("independent_site_submissions"))
            if obj(x).get("target_scope") == "sku"
        ),
        {},
    )
    base = dict(
        image=row.get("main_image_url"),
        sku=row.get("sku"),
        name=row.get("product_name"),
        developer=first(row.get("developer_name"), row.get("developer_uid")),
        development_date=row.get("development_date"),
        listing_count=len(listings),
        remark=row.get("remark"),
        progress=progress.get(row.get("progress_status"), "待确认"),
        reason_type=row.get("reason_type"),
    )
    if not listings:
        yield {
            **base,
            "listing_status": "未上架" if row.get("listing_status") == "unlisted" else None,
            "plan": "未提交"
            if row.get("listing_status") == "unlisted" and row.get("plan_label") == "未提交"
            else "待确认",
            "site_status": "已提交"
            if sku_site.get("submission_status") == "submitted"
            else "未提交",
            "proc": "待确认",
            "shipping": "待确认",
            "ad_status": "待确认",
        }
    for listing in listings:
        yield {
            **base,
            "item": listing.get("item_id"),
            "msku": listing.get("msku"),
            "store": first(listing.get("store_name"), listing.get("store_id")),
            "owner": first(listing.get("owner_display"), listing.get("owner_ref")),
            "listing_status": "已上架",
            "listing_date": listing.get("launch_date_cn"),
            "plan": first(listing.get("plan_label"), "待确认"),
            "proc": first(listing.get("proc_label"), "待确认"),
            "shipping": first(listing.get("domestic_shipping_status"), "待确认"),
            "site_status": listing.get("site_label"),
            "strike": listing.get("strike_price") if listing.get("strike_currency") else None,
            "strike_currency": listing.get("strike_currency"),
            "strike_effect": {"effective": "已生效", "ineffective": "未生效"}.get(
                listing.get("strike_effect")
            ),
            "price": listing.get("sale_price") if listing.get("sale_currency") else None,
            "price_currency": listing.get("sale_currency"),
            "ad_status": "已开启"
            if listing.get("ad_enabled") is True
            else "未开启"
            if listing.get("ad_enabled") is False
            else "待确认",
        }


def clearance_name(row):
    local = str(row.get("local_name") or "").strip()
    return first(
        str(row.get("product_name") or "").strip(),
        local if local and local != str(row.get("title") or "").strip() else None,
    )


def application_progress(row):
    target = num(first(row.get("approved_qty"), row.get("requested_qty")))
    sold = num(row.get("plan_sold_qty"))
    return (
        min(
            Decimal(100),
            max(Decimal(0), (sold * 100 / target).to_integral_value(rounding=ROUND_FLOOR)),
        )
        if sold is not None and target is not None and target > 0
        else None
    )


def management_owner(row):
    return (
        str(row.get("display_owner_name") or "").strip()
        or str(row.get("owner_ref") or "").strip()
        or "未分配"
    )


def management(row):
    live = num(row.get("v44_current_target_cost_usd"))
    saved = num(row.get("target_inventory_cost_usd"))
    cost = (
        live
        if live is not None and live >= 0
        else saved
        if saved is not None and saved >= 0
        else None
    )
    started = row.get("plan_start_date_la")
    submitted = row.get("submitted_at")
    if started is None and submitted:
        try:
            d = (
                submitted
                if isinstance(submitted, datetime)
                else datetime.fromisoformat(str(submitted).replace("Z", "+00:00"))
            )
            if d.tzinfo is not None:
                started = (d.astimezone(LA).date() + timedelta(days=1)).isoformat()
        except ValueError:
            pass
    return dict(
        item=row.get("item_id"),
        name=row.get("display_product_name"),
        sku=row.get("local_sku"),
        msku=row.get("msku"),
        store=first(row.get("store_name"), row.get("store_id")),
        owner=management_owner(row),
        task_id=row.get("id"),
        source="运营主动申请",
        applicant=first(row.get("applicant_name"), row.get("applicant_ref")),
        reason=row.get("reason"),
        methods=joined(items(row.get("methods_json"))),
        note=row.get("note"),
        requested=row.get("requested_qty"),
        approved=row.get("approved_qty"),
        reviewer=row.get("reviewed_by"),
        reviewed_at=stamp(first(row.get("reviewed_at"), row.get("approved_at")), LA),
        review_note=row.get("review_note"),
        target=first(row.get("approved_qty"), row.get("requested_qty")),
        sold=row.get("plan_sold_qty"),
        revenue=row.get("plan_sales_amount_usd"),
        progress=application_progress(row),
        target_cost=cost,
        submitted=stamp(submitted, LA),
        planned_start=started,
        due=row.get("planned_completion_date"),
        finished=stamp(row.get("finished_at"), LA),
        status=APP_STATUS.get(row.get("status"), row.get("status")),
        finish_reason=row.get("finish_reason"),
    )


def matches_management(row, filters):
    if (
        filters.store_refs
        and f"{row.get('source_account_ref')}::{row.get('store_id')}" not in filters.store_refs
    ):
        return False
    if filters.owner_names and management_owner(row) not in filters.owner_names:
        return False
    if filters.status != "all" and row.get("status") != filters.status:
        return False
    fields = {
        "sku": row.get("local_sku"),
        "msku": row.get("msku"),
        "item": row.get("item_id"),
        "name": row.get("display_product_name"),
    }
    values = (
        list(fields.values())
        + [management_owner(row)]
        + [row.get(k) for k in ("id", "reason", "note", "applicant_ref", "store_name", "owner_ref")]
        if filters.search_type == "all"
        else [fields.get(filters.search_type)]
    )
    return not filters.keyword.strip() or any(
        filters.keyword.strip().casefold() in str(v or "").casefold() for v in values
    )


def analysis(row, period, task=None):
    m = obj(row.get("metrics"))
    risk = first(row.get("risk"), "unknown")
    sold = num(m.get(f"sales_{period}d"))
    returns = num(m.get("returns_30d"))
    denominator = num(m.get("sales_30d"))
    rules = [r for r in items(row.get("rule_hits")) if isinstance(r, dict)]
    return dict(
        image=row.get("picture_url"),
        item=row.get("item_id"),
        name=clearance_name(row),
        sku=row.get("sku"),
        msku=row.get("msku"),
        store=first(row.get("store_name"), row.get("store_id")),
        owner=first(row.get("owner_name"), row.get("owner"), "未分配"),
        risk=RISK_NAMES.get(risk, risk),
        risk_source="待评估" if risk == "unknown" else "规则计算",
        risk_rules=joined(
            first(r.get("name"), r.get("label"), r.get("code"), r.get("rule_key")) for r in rules
        ),
        risk_reasons=joined(
            [
                *items(row.get("reasons")),
                *[r.get("reason") for r in items(row.get("signals")) if isinstance(r, dict)],
            ]
        ),
        wfs=row.get("available"),
        age=m.get("listing_days"),
        sellout=m.get("sellout_days") if m.get("sellout_is_infinite") is not True else None,
        sellout_infinite="是"
        if m.get("sellout_is_infinite") is True
        else "否"
        if m.get("sellout_is_infinite") is False
        else None,
        stock_cost=m.get("capital_at_cost_usd"),
        period=period,
        price=row.get("price_amount"),
        price_currency=row.get("price_currency_code"),
        sales=sold,
        daily=sold / period if sold is not None else None,
        revenue=m.get(f"revenue_{period}d_usd"),
        ads=m.get(f"ad_spend_{period}d_usd"),
        ad_ratio=m.get(f"ad_ratio_{period}d_percent"),
        profit=m.get(f"profit_{period}d_usd"),
        margin=m.get(f"margin_{period}d_percent"),
        return_rate=returns * 100 / denominator
        if returns is not None and denominator is not None and denominator > 0
        else None,
        returns=returns,
        return_denominator=denominator,
        rating=m.get("rating"),
        reviews=m.get("review_count"),
        task_status=APP_STATUS.get(task.get("status"), task.get("status")) if task else "待评估",
        task_id=task.get("id") if task else None,
        task_progress=application_progress(task) if task else None,
    )


def task_map(rows):
    # Input is the same application list as the page (submitted_at descending).
    active = {}
    latest = {}
    for r in rows:
        k = identity(r)
        latest.setdefault(k, r)
        if r.get("status") in ("pending", "running", "supplement", "ready", "paused"):
            active.setdefault(k, r)
    return active, latest


def matches_analysis(row, filters, active):
    m = obj(row.get("metrics"))
    risk = first(row.get("risk"), "unknown")
    age = num(m.get("listing_days"))
    cov = num(m.get("sellout_days"))
    infinite = m.get("sellout_is_infinite") is True
    available = num(row.get("available"))
    if available is None or available <= 0:
        return False
    quick = filters.quick
    # Existing page manual pool is empty; no persisted manual pool is read by this view.
    if quick == "manual":
        return False
    if quick == "value" and risk == "low":
        return False
    if quick == "untreated" and active:
        return False
    if quick == "auto" and risk not in ("high", "medium"):
        return False
    if quick == "age" and (age is None or age < 180):
        return False
    if quick == "coverage" and not infinite and (cov is None or cov < filters.high_coverage):
        return False
    if quick == "decline" and not any(
        "下滑" in str(r.get("reason") or "")
        for r in items(row.get("signals"))
        if isinstance(r, dict)
    ):
        return False
    fields = {
        "sku": row.get("sku"),
        "msku": row.get("msku"),
        "item": row.get("item_id"),
        "name": clearance_name(row),
    }
    values = (
        list(fields.values())
        + [
            first(row.get("store_name"), row.get("store_id")),
            first(row.get("owner_name"), row.get("owner"), "未分配"),
        ]
        if filters.search_type == "all"
        else [fields.get(filters.search_type)]
    )
    return not filters.keyword.strip() or any(
        filters.keyword.strip().casefold() in str(v or "").casefold() for v in values
    )


def analysis_sort(row, sort, period, *, can_view_cost=True):
    m = obj(row.get("metrics"))
    age = num(m.get("listing_days"))
    sales = num(m.get(f"sales_{period}d"))
    available = num(row.get("available"))
    # purchase_unit_cost_usd is a profit formula input: never use it for order
    # unless the caller holds field:sales:order-profit:gross-profit.
    cost = num(m.get("purchase_unit_cost_usd")) if can_view_cost else None
    value = available * cost if available is not None and cost is not None else None
    k = identity(row)
    if sort == "age":
        return (age is None, -age if age is not None else Decimal(0), k)
    if sort == "value":
        return (value is None, -value if value is not None else Decimal(0), k)
    if sort == "sales":
        return (sales is None, sales if sales is not None else Decimal(0), k)
    return (
        -{"high": 4, "medium": 3, "low": 2, "none": 1, "unknown": 0}.get(row.get("risk"), 0),
        value is None,
        -value if value is not None else Decimal(0),
        k,
    )
