"""Bounded, server-authorized CSV reports, sharing the application's existing export permissions."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.core.api import ApiError
from app.core.permissions import has_permission

LA = ZoneInfo("America/Los_Angeles")
DISPLAY_TZ = ZoneInfo("Asia/Taipei")
PROFIT = "field:sales:order-profit:gross-profit"
MARGIN = "field:sales:order-profit:profit-margin"
COST = "field:products:product-management:purchase-cost"
LOGISTICS = "field:products:product-management:logistics-cost"
LISTING_EXPORT = "action:products:listing-management:export"
PRODUCT_EXPORT = "action:products:product-management:export"
PAGE = {
    "performance": "page:products:new-product-analysis:view",
    "tracking": "page:products:launch-tracking:view",
    "sku-progress": "page:products:new-product-analysis:view",
    "clearance-analysis": "page:products:clearance-center:view",
    "clearance-management": "page:products:clearance-center:view",
}
REPORT_TITLE = {
    "performance": "新品详情",
    "tracking": "打品详情",
    "sku-progress": "新品管理",
    "clearance-analysis": "清货分析",
    "clearance-management": "清货管理",
}
# Synchronous bounded export. Over-limit results are rejected, never truncated.
LIMITS = {
    "performance": 2000,
    "tracking": 2000,
    "sku-progress": 10000,
    "clearance-analysis": 2000,
    "clearance-management": 2000,
}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    numeric: bool = False
    permissions: tuple[str, ...] = ()


def fields(spec: str, *, permission: tuple[str, ...] = ()) -> list[Field]:
    result = []
    for item in spec.split("|"):
        key, label = item.split(":", 1)
        numeric = key.endswith("#")
        result.append(Field(key.removesuffix("#"), label, numeric, permission))
    return result


BASE = fields("image:图片URL|item:商品ID|name:品名|sku:SKU|msku:MSKU|store:店铺|owner:负责人")
PURCHASE = fields(
    "suggested#:建议采购量|requested#:申请采购量|approved#:批准采购量|purchase_status:采购状态|purchase_reason:采购申请原因|purchase_store:采购店铺|purchase_review:采购审批意见|purchase_reviewer:采购审批人|purchase_reviewed_at:采购审批时间"
)
RISK_EVIDENCE = (PROFIT, MARGIN, COST, LOGISTICS)
CATALOG: dict[str, list[tuple[str, list[Field]]]] = {
    "performance": [
        ("基础信息", BASE + fields("site_url:独立站链接")),
        (
            "测评进度",
            fields(
                "days#:测评天数|qty7#:近7天销量|first_wfs:首次可售日期（洛杉矶）|first_order:首单日期（洛杉矶）|wfs#:WFS数量"
            ),
        ),
        (
            "自动评分",
            fields(
                "automatic#:自动评分|speed#:出单速度评分|ad#:广告有效性评分|profit_score#:利润空间评分|trust#:数据可信度评分|weight#:有效评分权重（%）|points#:加权得分"
            ),
        ),
        (
            "市场竞争",
            fields("market#:市场竞争评分|market_reason:市场评分依据|competitors:竞品商品ID"),
        ),
        (
            "综合评级",
            fields("total#:总分|grade:评级|risk_rules:风险命中规则|grade_confirmation:等级确认状态")
            + fields("risk_reasons:风险命中原因", permission=RISK_EVIDENCE),
        ),
        (
            "测评结果",
            fields(
                "flow_status:流程状态|evaluation_status:测评状态|decision:测评结果|confirmed_at:测评确认时间|failed_kind:未通过原因类型|failed_reason:未通过原因"
            ),
        ),
        ("采购信息", PURCHASE),
        (
            "复核信息",
            fields(
                "review_status:复核状态|review_request:复核申请原因|review_opinion:复核审批意见|review_reason_type:复核原因类型"
            ),
        ),
        ("人工维护", fields("remark:备注")),
    ],
    "tracking": [
        ("基础信息", BASE),
        ("初始测评", fields("initial_grade:初始评级|suggested#:建议采购量|approved#:批准采购量")),
        (
            "跟踪信息",
            fields(
                "tracking_start:追踪起点|listing_days#:上架天数|first_wfs:WFS首次可售日期（洛杉矶）|tracking_stage:跟踪阶段"
            ),
        ),
        (
            "经营数据",
            fields(
                "period#:数据周期（天）|elapsed#:实际天数|sales#:周期销量|acos#:ACOS（%）|wfs#:当前库存"
            )
            + fields("margin#:利润率（%）", permission=(MARGIN,)),
        ),
        (
            "系统判定",
            fields("tracking_advice:系统建议|tracking_rules:触发规则")
            + fields("tracking_rule_reasons:规则触发原因", permission=RISK_EVIDENCE),
        ),
        (
            "人工判定",
            fields(
                "tracking_result:打品结果|tracking_reason:复盘依据|tracking_actor:判定人|tracking_at:判定时间"
            ),
        ),
        ("首批采购", [x for x in PURCHASE if x.key not in {"suggested", "approved"}]),
        (
            "后续采购",
            fields(
                "replenishment_status:后续采购状态|replenishment_requested#:后续申请数量|replenishment_reason:后续采购备注|replenishment_approved#:后续批准数量|replenishment_store:后续采购店铺|replenishment_review:后续审批意见"
            ),
        ),
    ],
    "sku-progress": [
        (
            "产品信息",
            fields(
                "image:图片URL|sku:SKU|name:品名|developer:开发人员|development_date:开品时间|listing_count#:Listing数量"
            ),
        ),
        (
            "Listing信息",
            fields(
                "item:商品ID|msku:MSKU|store:店铺|owner:负责人|listing_status:上架状态|listing_date:上架日期"
            ),
        ),
        ("采购物流", fields("plan:采购计划状态|proc:采购进度|shipping:国内发货状态")),
        ("独立站", fields("site_status:独立站上架状态")),
        (
            "价格及广告",
            fields(
                "strike#:划线价|strike_currency:划线价币种|strike_effect:划线价生效状态|price#:售价|price_currency:售价币种|ad_status:广告状态"
            ),
        ),
        ("推进管理", fields("remark:备注|progress:推进状态|reason_type:推进原因类型")),
    ],
    "clearance-analysis": [
        ("商品信息", BASE),
        (
            "风险信息",
            fields("risk:风险等级|risk_source:识别来源|risk_rules:触发风险规则")
            + fields("risk_reasons:风险原因", permission=RISK_EVIDENCE),
        ),
        (
            "库存信息",
            fields(
                "wfs#:WFS可售数量|age#:库龄（天）|sellout#:预计售罄天数|sellout_infinite:预计售罄无限"
            )
            + fields(
                "stock_cost#:库存成本（USD）",
                permission=(PROFIT, COST, LOGISTICS),
            ),
        ),
        (
            "销售表现",
            fields(
                "period#:数据周期（天）|price#:售价|price_currency:售价币种|sales#:销量|daily#:日均销量|revenue#:销售额（USD）"
            ),
        ),
        ("广告表现", fields("ads#:广告费（USD）|ad_ratio#:广告占比（%）", permission=(PROFIT,))),
        (
            "利润表现",
            fields("profit#:利润（USD）", permission=(PROFIT,))
            + fields("margin#:利润率（%）", permission=(PROFIT, MARGIN)),
        ),
        (
            "退货表现",
            fields(
                "return_rate#:30天退货率（%）|returns#:30天退货次数|return_denominator#:退货率计算分母"
            ),
        ),
        ("商品评价", fields("rating#:商品评分|reviews#:评价数量")),
        ("清货状态", fields("task_status:任务状态|task_id:清货单号|task_progress#:清货进度（%）")),
    ],
    "clearance-management": [
        ("商品信息", fields("item:商品ID|name:品名|sku:SKU|msku:MSKU|store:店铺|owner:负责人")),
        (
            "申请信息",
            fields(
                "task_id:清货单号|source:申请来源|applicant:申请人|reason:清货原因|methods:清货方式|note:申请备注"
            ),
        ),
        (
            "审批信息",
            fields(
                "requested#:申请清货量|approved#:批准清货量|reviewer:审批人|reviewed_at:审批时间|review_note:审批意见"
            ),
        ),
        (
            "执行情况",
            fields(
                "target#:目标清货量|sold#:已销售数量|revenue#:总销售额（USD）|progress#:清货进度（%）"
            ),
        ),
        (
            "成本信息",
            fields("target_cost#:目标库存成本（USD）", permission=(PROFIT, COST, LOGISTICS)),
        ),
        (
            "时间信息",
            fields(
                "submitted:提交时间（洛杉矶）|planned_start:计划开始日期（洛杉矶）|due:计划截止日期（洛杉矶）|finished:完成时间（洛杉矶）"
            ),
        ),
        ("任务管理", fields("status:任务状态|finish_reason:结束原因")),
    ],
}


def fail(code: str, message: str, status: int = 422):
    raise ApiError(code=code, message=message, status_code=status)


def authorize(principal, report: str):
    if report not in PAGE:
        fail("REPORT_EXPORT_UNKNOWN", "不存在的导出报表", 404)
    action = PRODUCT_EXPORT if report == "sku-progress" else LISTING_EXPORT
    if not has_permission(principal, PAGE[report]) or not has_permission(principal, action):
        fail("FORBIDDEN", "当前账号没有该页面及对应导出权限", 403)
    try:
        actor = int(principal.user_id)
    except (ValueError, TypeError):
        fail("FORBIDDEN", "请使用真实登录账号导出", 403)
    if actor <= 0:
        fail("FORBIDDEN", "请使用真实登录账号导出", 403)
    return actor


def allowed_fields(principal, report):
    authorize(principal, report)
    return [
        (g, [f for f in fs if all(has_permission(principal, k) for k in f.permissions)])
        for g, fs in CATALOG[report]
    ]


def public_catalog(principal, report):
    return {
        "groups": [
            {"title": g, "fields": [{"key": f.key, "label": f.label} for f in fs]}
            for g, fs in allowed_fields(principal, report)
            if fs
        ],
        "max_rows": LIMITS[report],
    }


def selected_fields(principal, report, keys):
    allowed = {f.key: f for _, fs in allowed_fields(principal, report) for f in fs}
    if not keys or len(keys) != len(set(keys)):
        fail("REPORT_EXPORT_COLUMNS_INVALID", "请选择不重复的导出字段")
    known = {f.key for _, fs in CATALOG[report] for f in fs}
    if any(k not in known for k in keys):
        fail("REPORT_EXPORT_COLUMNS_INVALID", "存在未登记的导出字段")
    if any(k not in allowed for k in keys):
        fail("FORBIDDEN", "导出字段权限不足", 403)
    return [allowed[k] for k in keys]


def num(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def first(*values):
    return next((v for v in values if v is not None and v != ""), None)


def obj(v):
    return v if isinstance(v, dict) else {}


def items(v):
    return v if isinstance(v, list) else []


def joined(values):
    return " / ".join(str(v) for v in values if v is not None and v != "") or None


def csv_cell(value, field):
    if field.numeric:
        n = num(value)
        return format(n, "f") if n is not None else ""
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple, set)):
        raise ValueError("export field must be a flattened scalar: " + field.key)
    if isinstance(value, datetime):
        value = stamp(value)
    s = str(value).replace("\x00", "")
    # Do not emit Excel formulas from titles, notes, seller identifiers or links.
    if s.lstrip().startswith(("=", "+", "-", "@")) or s.startswith(("\t", "\r", "\n")):
        return "'" + s
    if (
        field.key in {"sku", "msku", "item", "task_id"}
        and s.isdigit()
        and (len(s) > 15 or (len(s) > 1 and s[0] == "0"))
    ):
        return "'" + s
    return s


def make_csv(rows, columns):
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow([f.label for f in columns])
    for row in rows:
        writer.writerow([csv_cell(row.get(f.key), f) for f in columns])
    return output.getvalue().encode("utf-8-sig")


def stamp(value, tz=DISPLAY_TZ):
    if value is None or value == "":
        return None
    try:
        d = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
        if d.tzinfo is None:
            return None
        return d.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def identity(row):
    key = tuple(str(row.get(k) or "") for k in ("source_account_ref", "store_id", "item_id"))
    if not all(key):
        fail("REPORT_EXPORT_IDENTITY_INVALID", "导出数据身份缺失", 409)
    return key


def iter_pages(fetch, *, size, limit, key, accounts, has_more=False):
    """Fetch the scoped server pages, abort on duplicate identity/changed exact totals.

    Some Clearance candidate lists have no exact count; use their has_more contract.
    Never return a truncated file, even if the final server page is sparse.
    """
    seen = set()
    expected = None
    for page in range(1, (limit + size - 1) // size + 2):
        data = fetch(page, size)
        rows = data.get("items")
        if not isinstance(rows, list) or len(rows) > size:
            fail("REPORT_EXPORT_PAGE_INVALID", "分页回执异常，请刷新后重新导出", 409)
        total = data.get("total")
        if isinstance(total, int):
            if total > limit:
                fail("REPORT_EXPORT_LIMIT", f"导出超过{limit}条，请缩小筛选范围")
            if expected is None:
                expected = total
            elif expected != total:
                fail("REPORT_EXPORT_STALE", "导出期间数据发生变化，请重新导出", 409)
        elif not has_more:
            fail("REPORT_EXPORT_PAGE_INVALID", "分页总数缺失", 409)
        for row in rows:
            value = key(row)
            if value[0] not in accounts:
                fail("DATA_SCOPE_DENIED", "导出数据范围异常", 403)
            if value in seen:
                fail("REPORT_EXPORT_STALE", "导出期间出现重复数据，请重新导出", 409)
            seen.add(value)
            if len(seen) > limit:
                fail("REPORT_EXPORT_LIMIT", f"导出超过{limit}条，请缩小筛选范围")
        if rows:
            yield rows
        if has_more:
            if not data.get("has_more"):
                if expected is not None and len(seen) != expected:
                    fail("REPORT_EXPORT_STALE", "分页数量不一致，请重新导出", 409)
                return
        elif expected is not None and len(seen) == expected:
            return
        elif not rows or len(rows) < size:
            fail("REPORT_EXPORT_STALE", "分页数量不一致，请重新导出", 409)
    fail("REPORT_EXPORT_LIMIT", f"导出超过{limit}条或分页未结束，请缩小筛选范围")


def audit_fingerprint(filters):
    return hashlib.sha256(
        json.dumps(filters, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()
