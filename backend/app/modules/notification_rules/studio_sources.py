"""Closed page adapters. A client never supplies SQL, columns or recipient addresses for a scan."""

import operator
import re
from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Parameter(Strict):
    label: str
    unit: str = ""
    choices: dict[str, str] = {}
    sample: str | int | float
    initial: int | float = 0
    op: str = "大于"


def num(label: str, unit: str, sample: int, threshold: int, op: str = "大于") -> Parameter:
    return Parameter(label=label, unit=unit, sample=sample, initial=threshold, op=op)


def enum(label: str, **choices: str) -> Parameter:
    return Parameter(label=label, choices=choices, sample=next(iter(choices.values())), op="属于")


def enum_map(label: str, choices: dict[str, str], sample: str) -> Parameter:
    return Parameter(label=label, choices=choices, sample=sample, op="属于")


def enum_ci(label: str, choices: dict[str, str], sample: str) -> Parameter:
    return enum_map(label, choices | {k.lower(): v for k, v in choices.items()}, sample)


PMC = "pmc_purchase_board"
TASK = "data_center_task_center"
DATA = {
    PMC: {
        "overdue_days": num("逾期天数", "天", 5, 3),
        "stage_code": enum("采购阶段", S2="S2", S3="S3", S4="S4"),
        "wfs_not_ready": enum("WFS未就绪", true="是", false="否"),
        "quantity_total": num("采购数量", "件", 360, 200),
        "quantity_allocated": num("已分配数量", "件", 12, 10),
        "quantity_received": num("已收货数量", "件", 12, 10),
        "remaining_quantity": num("剩余数量", "件", 12, 10),
        "threshold_days": num("预警阈值天数", "天", 12, 10),
        "purchase_cycle_days": num("采购交期", "天", 7, 7),
        "sku_cycle_days": num("实际采购交期", "天", 7, 7),
        "sku_cycle_unstable": enum("实际采购交期不稳定", true="是", false="否"),
        "approval_cycle_days": num("审批周期", "天", 3, 3),
        "amount_allocated": num("金额", "USD", 120, 100),
        "unit_price": num("单价", "USD", 12, 10),
        "progress_percent": num("收货进度", "%", 40, 50, "小于"),
    },
    TASK: {
        "status": enum("运行状态", failed="失败", succeeded="成功"),
        "interface_key": enum(
            "同步任务",
            purchasePlanList="采购计划同步",
            purchaseOrderList="采购单同步",
            purchaseReceiptOrderList="采购入库同步",
        ),
        "elapsed": num("运行时长", "分钟", 16, 10),
        "work_items_total": num("任务项总数", "项", 12, 10),
        "work_items_failed": num("失败项数", "项", 12, 10),
        "work_items_succeeded": num("成功项数", "项", 12, 10),
        "records_seen": num("读取记录数", "条", 12, 10),
        "records_written": num("写入记录数", "条", 12, 10),
        "trigger_type": enum("触发", schedule="自动", retry="重试", manual="手动"),
    },
    "products_listing_management": {
        "wfs_available_quantity": num("WFS可售库存", "件", 6, 10, "小于"),
        "inbound_quantity": num("在途数量", "件", 12, 15, "小于"),
        "sales_7d": num("近7天销量", "件", 40, 20),
        "available_quantity": num("可用库存", "件", 12, 10),
        "sales_14d": num("近14天销量", "件", 12, 10),
        "sales_30d": num("近30天销量", "件", 12, 10),
        "average_rating": num("平均评分", "分", 3, 4, "小于"),
        "review_count": num("评论数", "条", 24, 20),
        "strike_price_amount": num("划线价", "USD", 19.99, 20, "小于"),
        "sale_price_amount": num("在售价", "USD", 16.99, 15, "小于"),
        "ad_spend_30d_amount": num("近30天广告费", "USD", 25, 20),
        "lifecycle_status": enum_map(
            "生命周期",
            {
                "测品期": "测品期",
                "打品期": "打品期",
                "启动期": "启动期",
                "上升期": "上升期",
                "稳定期": "稳定期",
                "下滑期": "下滑期",
                "滞销期": "滞销期",
                "断货期": "断货期",
                "修复期": "修复期",
            },
            "稳定期",
        ),
        "product_grade": enum_map(
            "listing等级", {"A": "A级", "B": "B级", "C": "C级", "exception": "异常"}, "A级"
        ),
        "buybox_status": enum_ci(
            "购物车状态",
            {
                "NORMAL": "正常",
                "正常": "正常",
                "PRIMARY": "拥有",
                "WON": "拥有",
                "WINNING": "拥有",
                "OWNED": "拥有",
                "拥有": "拥有",
                "LOST": "购物车丢失",
                "NOT_OWNED": "未拥有购物车",
                "SECONDARY": "未拥有购物车",
                "OTHER": "未拥有购物车",
                "未拥有": "未拥有购物车",
                "NOT_FOUND": "未找到购物车",
                "CART_NOT_FOUND": "未找到购物车",
                "OUT_OF_STOCK": "缺货",
                "UNAVAILABLE": "不可购买",
                "FETCH_ERROR": "检测失败",
                "ERROR": "检测失败",
                "TIMEOUT": "检测失败",
            },
            "购物车丢失",
        ),
        "is_hijacked": enum("是否被跟卖", true="是", false="否"),
        "fulfillment_type_name": enum_map(
            "发货方式",
            {
                "WFS": "WFS",
                "Walmart Fulfilled": "Walmart Fulfilled",
                "WFS Eligible": "WFS Eligible",
                "Seller Fulfilled": "Seller Fulfilled",
            },
            "WFS",
        ),
    },
    "sales_daily_sales": {
        "sales_amount": num("日销售额", "USD", 840, 1000, "小于"),
        "order_count": num("订单量", "单", 36, 50, "小于"),
        "sales_qty": num("销量", "件", 57, 60, "小于"),
        "return_qty": num("退货数量", "件", 12, 10),
        "gross_sales_qty": num("毛销量", "件", 12, 10),
        "gross_order_count": num("毛订单量", "单", 12, 10),
        "wfs_available_quantity": num("WFS可售库存", "件", 12, 10),
        "average_price": num("平均售价", "USD", 25, 20, "小于"),
        "sample_qty": num("送样量", "件", 12, 10),
        "sample_amount": num("送样金额", "USD", 120, 100),
        "refund_amount": num("退款金额", "USD", 24, 20),
        "return_rate_30d": num("退货率30天", "%", 25, 20),
        "ad_spend_amount": num("广告费", "USD", 25, 20),
        "sem_ad_spend_amount": num("SEM费用", "USD", 25, 20),
        "total_ad_spend_amount": num("总广告费", "USD", 50, 40),
        "ad_ratio": num("广告占比", "%", 10, 5),
        "wfs_fee_total_amount": num("WFS总配送费", "USD", 12, 10),
        "wfs_low_price_surcharge_amount": num("低价配送附加费", "USD", 3, 2),
        "wfs_fee_unit_amount": num("WFS配送单价", "USD", 1.5, 1),
        "commission_fee_amount": num("佣金", "USD", 12, 10),
        "purchase_cost_total_usd": num("采购总成本", "USD", 100, 80),
        "purchase_cost_unit_cny": num("采购单价", "CNY", 20, 15),
        "first_leg_cost_total_usd": num("头程总成本", "USD", 50, 40),
        "first_leg_cost_unit_cny": num("头程单价", "CNY", 5, 4),
        "storage_fee_total_amount": num("总仓储费", "USD", 10, 8),
        "storage_fee_unit_amount": num("仓储单价", "USD", 0.5, 0.4),
        "gross_profit_amount": num("订单利润", "USD", 20, 10, "小于"),
        "gross_margin": num("利润率", "%", 15, 10, "小于"),
        "roi": num("ROI", "%", 50, 30, "小于"),
        "cost_status": enum_map(
            "成本状态", {"complete": "已完成", "partial": "部分缺失", "missing": "待补齐"}, "待补齐"
        ),
    },
    "sales_order_profit": {
        "gross_profit_amount": num("日毛利", "USD", 7, 10, "小于"),
        "sales_amount": num("日销售额", "USD", 120, 100),
        "refund_amount": num("退款金额", "USD", 24, 20),
        "sales_qty": num("销量", "件", 12, 10),
        "order_count": num("订单量", "单", 12, 10),
        "return_qty": num("退货数量", "件", 12, 10),
        "store_count": num("店铺数", "家", 12, 10),
        "item_count": num("商品数", "个", 12, 10),
        "average_price": num("平均售价", "USD", 25, 20, "小于"),
        "ad_spend_amount": num("广告费", "USD", 25, 20),
        "sem_ad_spend_amount": num("SEM费用", "USD", 25, 20),
        "total_ad_spend_amount": num("总广告费", "USD", 50, 40),
        "ad_ratio": num("广告占比", "%", 10, 5),
        "wfs_fee_total_amount": num("WFS总配送费", "USD", 12, 10),
        "wfs_low_price_surcharge_amount": num("低价配送附加费", "USD", 3, 2),
        "commission_fee_amount": num("佣金", "USD", 12, 10),
        "purchase_cost_total_usd": num("采购总成本", "USD", 100, 80),
        "first_leg_cost_total_usd": num("头程总成本", "USD", 50, 40),
        "storage_fee_total_amount": num("总仓储费", "USD", 10, 8),
        "total_cost_amount": num("总成本", "USD", 80, 100),
        "average_profit_per_order": num("平均利润/单", "USD", 6.8, 5),
        "gross_margin": num("利润率", "%", 15, 10, "小于"),
        "roi": num("ROI", "%", 50, 30, "小于"),
        "cost_status": enum_map(
            "成本状态", {"complete": "已完成", "partial": "部分缺失", "missing": "待补齐"}, "待补齐"
        ),
    },
    "warehouse_wfs_fee_alert": {
        "status": enum("核对状态", diff="差异", lx_only="仅领星", report_only="仅报表", ok="一致"),
        "lingxing_rows": num("领星行数", "行", 21, 10),
        "report_rows": num("报表行数", "行", 25, 10),
        "row_gap": num("行数差绝对值", "行", 12, 10),
    },
    "products_product_management": {
        "calculation_status": enum(
            "测算状态",
            pricing_unavailable="无法定价",
            invalid_denominator="定价分母异常",
            storage_unavailable="仓储费缺失",
            ok="正常",
        ),
        "suggested_price_usd": num("建议售价", "USD", 45, 50, "小于"),
        "minimum_price_usd": num("最低售价", "USD", 35, 40, "小于"),
        "wfs_fulfillment_fee_usd": num("WFS履约费", "USD", 12, 10),
        "estimated_storage_fee_usd": num("预计仓储费", "USD", 12, 10),
        "clearance_price_usd": num("清仓价", "USD", 12, 10),
        "package_volume_cuft": num("包装体积", "ft³", 12, 10),
        "first_leg_fee_cny": num("头程运费", "CNY", 12, 10),
        "daily_storage_fee_per_unit_usd": num("每日仓储费", "USD", 0.5, 0.4),
        "product_grade": enum_map(
            "产品等级", {"A": "A级", "B": "B级", "C": "C级", "exception": "异常"}, "A级"
        ),
    },
}
# SQL returns one row per business identity and only the permitted facts. Filter timestamps
# outside the adapter so stale or future rows cannot clear an existing match.
QUERIES = {
    PMC: """SELECT
 jsonb_build_array(order_sn,order_item_id,plan_key)::text AS obj,
 store_id,store_name,sku AS local_sku,owner_name,
 order_sn AS label, calculated_at AS observed,owner_uid,overdue_days,stage_code,
 wfs_not_ready,quantity_total,
 quantity_allocated,quantity_received,remaining_quantity,threshold_days,
 purchase_cycle_days,sku_cycle_days,sku_cycle_unstable,approval_cycle_days,
 amount_allocated,unit_price,round(progress_ratio*100) AS progress_percent,
 (store_attributed AND stage_code IN ('S2','S3','S4')
 AND overdue_days>0) AS admitted FROM dws_purchase_board WHERE source_account_ref=:account
 AND (overdue_days=0 OR due_date+overdue_days=(calculated_at AT TIME ZONE 'UTC')::date)""",
    TASK: """SELECT id::text AS obj,interface_key AS label,finished_at AS observed,status,
 interface_key,extract(epoch FROM finished_at-started_at)/60 AS elapsed,
 work_items_total,work_items_failed,work_items_succeeded,records_seen,records_written,trigger_type
 FROM gov_integration_sync_runs WHERE source_account_ref=:account AND provider='lingxing'
 AND status IN ('failed','succeeded') AND interface_key IN
 ('purchasePlanList','purchaseOrderList','purchaseReceiptOrderList')""",
    "products_listing_management": """SELECT
 jsonb_build_array(store_id,item_id)::text AS obj,
 concat_ws(' / ',store_name,coalesce(msku,item_id)) AS label, calculated_at AS observed,
 wfs_available_quantity,inbound_quantity,sales_7d,available_quantity,sales_14d,sales_30d,
 store_id,store_name,local_sku,average_rating,review_count,
 strike_price_amount,sale_price_amount,ad_spend_30d_amount,lifecycle_status,
 product_grade,buybox_status,is_hijacked,fulfillment_type_name FROM mart_listing_management_current
 WHERE source_account_ref=:account""",
    "sales_daily_sales": """SELECT
 jsonb_build_array(business_date_la,store_id,item_id)::text AS obj,
 concat_ws(' / ',business_date_la,store_id,item_id) AS label, calculated_at AS observed,
 store_id,store_name,local_sku,sales_amount,order_count,sales_qty,return_qty,
 gross_sales_qty,gross_order_count,wfs_available_quantity,
 sales_amount / nullif(sales_qty,0) AS average_price,
 sample_qty,sample_amount,refund_amount,
 round(return_rate_30d*100,2) AS return_rate_30d,
 ad_spend_amount,sem_ad_spend_amount,
 ad_spend_amount + sem_ad_spend_amount AS total_ad_spend_amount,
 round(ad_ratio*100,2) AS ad_ratio,
 wfs_fee_total_amount,wfs_low_price_surcharge_amount,wfs_fee_unit_amount,
 commission_fee_amount,purchase_cost_total_usd,purchase_cost_unit_cny,
 first_leg_cost_total_usd,first_leg_cost_unit_cny,
 storage_fee_total_amount,storage_fee_unit_amount,
 gross_profit_amount,round(gross_margin*100,2) AS gross_margin,
 round(roi*100,2) AS roi,cost_status FROM mart_daily_sales_item_day
 WHERE source_account_ref=:account AND sales_currency_code='USD'
 AND business_date_la IN (:business_day,:previous_day)""",
    "sales_order_profit": """SELECT
 jsonb_build_array(business_date_la,local_sku)::text AS obj,
 concat_ws(' / ',business_date_la,local_sku) AS label,calculated_at AS observed,
 local_sku,gross_profit_amount,sales_amount,refund_amount,
 sales_qty,order_count,return_qty,store_count,item_count,
 sales_amount / nullif(sales_qty,0) AS average_price,
 ad_spend_amount,sem_ad_spend_amount,
 ad_spend_amount + sem_ad_spend_amount AS total_ad_spend_amount,
 round((ad_spend_amount + sem_ad_spend_amount) / nullif(sales_amount,0) * 100, 2) AS ad_ratio,
 wfs_fee_total_amount,wfs_low_price_surcharge_amount,commission_fee_amount,
 purchase_cost_total_usd,first_leg_cost_total_usd,storage_fee_total_amount,
 sales_amount - gross_profit_amount AS total_cost_amount,
 gross_profit_amount / nullif(order_count,0) AS average_profit_per_order,
 round(gross_margin*100,2) AS gross_margin,roi,cost_status FROM mart_order_profit_sku_day
 WHERE source_account_ref=:account AND sales_currency_code='USD'
 AND gross_profit_currency_code='USD'
 AND business_date_la IN (:business_day,:previous_day)""",
    "warehouse_wfs_fee_alert": """SELECT
 jsonb_build_array(store_id,report_key,fee_type)::text AS obj,
 concat_ws(' / ',store_id,report_key,fee_type) AS label, refreshed_at AS observed,
 store_id,status,lingxing_rows,report_rows,
 abs(lingxing_rows-report_rows) AS row_gap FROM mart_walmart_wfs_fee_checks
 WHERE source_account_ref=:account""",
    "products_product_management": """SELECT p.identity_id::text AS obj,
 coalesce(i.lingxing_sku_code,i.lingxing_sku_id) AS label,p.calculated_at AS observed,
 i.lingxing_sku_code AS local_sku,p.calculation_status,p.suggested_price_usd,p.minimum_price_usd,
 p.wfs_fulfillment_fee_usd,p.estimated_storage_fee_usd,
 p.clearance_price_usd,p.package_volume_cuft,
 p.first_leg_fee_cny,p.daily_storage_fee_per_unit_usd,p.product_grade
 FROM dws_product_management_pricing_current p JOIN dwd_lingxing_sku_identity_index i
 ON p.identity_id=i.id WHERE i.source_account_ref=:account AND i.is_active""",
}
INVENTORY = "warehouse_inventory_alert"
LISTING = "products_listing_management"
DATA[INVENTORY] = DATA[LISTING].copy()
QUERIES[INVENTORY] = QUERIES[LISTING]

# 2026-12-24 产品/销售/广告/仓库 菜单数据源覆盖：4 个可接入页追加在既有 8 个 key 之后，
# 与 studio_runtime.TITLES 同序；字段与来源见
# docs/delivery/notification-studio-four-groups-coverage-requirements.md §3。
DATA["ads_sem_campaigns"] = {
    "impressions": num("展示", "次", 1200, 1000),
    "clicks": num("点击", "次", 60, 50),
    "ad_spend": num("花费", "USD", 25, 20),
    "sales": num("销售额", "USD", 100, 80),
    "ctr": num("点击率", "%", 0.5, 1, "小于"),
    "roas": num("ROAS", "倍", 1.5, 2, "小于"),
}
DATA["sales_review_accelerator"] = {
    "reviews_collected": num("近7天新增评论", "条", 12, 10),
    "status": enum_map(
        "报名状态",
        {
            "ENROLLED": "报名中",
            "COMPLETED": "已完成",
            "EXPIRED": "已过期",
            "UNENROLLED": "已退出",
            "CANCELLED": "已取消",
        },
        "报名中",
    ),
}
DATA["products_new_product_analysis"] = {
    "score": num("自动评分", "分", 55, 60, "小于"),
    "sales_units": num("销量", "件", 120, 100),
    "sales_orders": num("订单量", "单", 40, 30),
    "sales_amount_usd": num("销售额", "USD", 800, 600),
    "ad_spend_usd": num("广告费", "USD", 80, 60),
    "ad_clicks": num("广告点击", "次", 500, 400),
    "ad_spend_ratio_pct": num("广告占比", "%", 12, 10),
    "acos_pct": num("ACOS", "%", 35, 30),
    "profit_usd": num("利润", "USD", 120, 100),
    "profit_margin_pct": num("利润率", "%", 5, 10, "小于"),
    "roi": num("ROI", "%", 30, 50, "小于"),
    "returned_units": num("退货数量", "件", 5, 10),
    "return_rate_units_pct": num("退货率", "%", 8, 5),
}
DATA["products_launch_tracking"] = {
    "wfs_available_qty": num("WFS可售库存", "件", 20, 10, "小于"),
    "purchase_suggested_qty": num("采购建议数量", "件", 30, 20),
    "purchase_approved_qty": num("采购批准数量", "件", 30, 20),
    "cumulative_sales_units": num("累计销量", "件", 150, 100),
    "cumulative_sales_orders": num("累计订单量", "单", 60, 50),
    "cumulative_sales_amount_usd": num("累计销售额", "USD", 1200, 1000),
    "cumulative_ad_spend_usd": num("累计广告费", "USD", 120, 100),
    "cumulative_ad_clicks": num("累计广告点击", "次", 800, 600),
    "cumulative_profit_usd": num("累计利润", "USD", 200, 150),
    "cumulative_roi": num("累计ROI", "%", 40, 30, "小于"),
    "cumulative_profit_margin_pct": num("累计利润率", "%", 15, 10, "小于"),
    "returned_units": num("退货数量", "件", 5, 10),
    "return_rate_units_pct": num("退货率", "%", 8, 5),
    "final_result": enum_map(
        "最终结果", {"打品成功": "打品成功", "打品失败": "打品失败"}, "打品成功"
    ),
}
QUERIES["ads_sem_campaigns"] = """SELECT
 jsonb_build_array(d.store_id,d.report_date,d.campaign_id,d.item_id)::text AS obj,
 concat_ws(' / ',d.report_date::text,coalesce(d.campaign_name,d.campaign_id),d.item_id) AS label,
 d.last_seen_at AS observed,d.store_id,
 (SELECT max(nullif(btrim(s.store_name),'')) FROM dim_lingxing_stores s
  WHERE s.source_account_ref=d.source_account_ref AND s.store_id=d.store_id) AS store_name,
 d.campaign_id,d.campaign_name,d.sku,d.item_id,d.report_date,d.source_account_ref,
 d.impressions,d.clicks,d.ad_spend,d.sales,
 round(100.0*d.clicks/nullif(d.impressions,0),2) AS ctr,
 round(d.sales/nullif(d.ad_spend,0),2) AS roas
 FROM ods_walmart_sem_performance_daily d
 WHERE d.source_account_ref=:account AND d.missing_since IS NULL"""
QUERIES["sales_review_accelerator"] = """SELECT
 jsonb_build_array(d.store_id,d.snapshot_date,d.item_id)::text AS obj,
 concat_ws(' / ',d.snapshot_date::text,coalesce(d.sku,d.item_id),d.item_id) AS label,
 d.synced_at AS observed,d.store_id,
 (SELECT max(nullif(btrim(s.store_name),'')) FROM dim_lingxing_stores s
  WHERE s.source_account_ref=d.source_account_ref AND s.store_id=d.store_id) AS store_name,
 d.snapshot_date,d.item_id,d.sku,d.status,d.reviews_collected,d.enrolled_at,d.date_range,
 d.source_account_ref
 FROM ods_walmart_review_accelerator_snapshots d
 WHERE d.source_account_ref=:account AND d.date_range='7DAYS'"""
QUERIES["products_new_product_analysis"] = """SELECT
 jsonb_build_array(r.store_id,r.item_id)::text AS obj,
 concat_ws(' / ',r.store_name,coalesce(r.msku,r.sku,r.item_id)) AS label,
 p.calculated_at AS observed,
 r.store_id,r.store_name,r.sku AS local_sku,r.msku,r.item_id,r.owner_name,r.source_account_ref,
 p.score,p.sales_units,p.sales_orders,p.sales_amount_usd,p.ad_spend_usd,p.ad_clicks,
 p.ad_spend_ratio_pct,p.acos_pct,p.profit_usd,p.profit_margin_pct,p.roi,
 p.returned_units,p.return_rate_units_pct,p.data_status,p.data_coverage_json
 FROM biz_new_product_registry r JOIN biz_new_product_performance_current p
 ON p.registry_id=r.id
 WHERE r.source_account_ref=:account AND r.is_currently_tagged"""
QUERIES["products_launch_tracking"] = """SELECT
 jsonb_build_array(r.store_id,r.item_id)::text AS obj,
 concat_ws(' / ',r.store_name,coalesce(r.msku,r.sku,r.item_id)) AS label,
 t.calculated_at AS observed,
 r.store_id,r.store_name,r.sku AS local_sku,r.msku,r.item_id,r.owner_name,r.source_account_ref,
 t.wfs_available_qty,t.purchase_suggested_qty,t.purchase_approved_qty,
 t.cumulative_sales_units,t.cumulative_sales_orders,t.cumulative_sales_amount_usd,
 t.cumulative_ad_spend_usd,t.cumulative_ad_clicks,t.cumulative_profit_usd,
 t.cumulative_roi,t.cumulative_profit_margin_pct,t.returned_units,
 t.return_rate_units_pct,t.final_result,t.data_status
 FROM biz_new_product_tracking_current t JOIN biz_new_product_registry r
 ON r.id=t.registry_id
 WHERE r.source_account_ref=:account AND r.is_currently_tagged"""
TOKEN = re.compile(r"{([^{}]+)}")
OPS = {
    "大于": operator.gt,
    "小于": operator.lt,
    "等于": operator.eq,
    "大于等于": operator.ge,
    "小于等于": operator.le,
}


class Condition(Strict):
    key: str
    op: str
    value: FiniteFloat | list[str]


SCOPES = {
    LISTING: ["store", "owner", "sku"],
    INVENTORY: ["store", "owner", "sku"],
    PMC: ["store", "owner", "sku"],
    TASK: [],
    "sales_daily_sales": ["store", "sku"],
    "sales_order_profit": ["sku"],
    "warehouse_wfs_fee_alert": ["store"],
    "products_product_management": ["sku"],
    "ads_sem_campaigns": ["store"],
    "sales_review_accelerator": ["store"],
    "products_new_product_analysis": ["store", "sku"],
    "products_launch_tracking": ["store", "sku"],
}


class ScopeItem(Strict):
    ref: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=512)
    label: str = Field(min_length=1, max_length=600)


def bound(value: str | list[str] | None) -> set[str]:
    return {value} if isinstance(value, str) else set(value or [])


class Spec(Strict):
    k: str
    account: str | list[str] | None = None
    scope: Literal["all", "store", "owner", "sku"] = "all"
    selections: list[ScopeItem] = Field(default_factory=list, max_length=100)
    maxAge: int | None = Field(default=None, ge=1, le=10080)
    name: str = Field(min_length=1, max_length=80)
    match: Literal["全部满足", "任一满足"]
    conditions: list[Condition] = Field(min_length=1, max_length=12)
    to: list[str] = Field(max_length=10)
    timing: Literal["立即发送", "每日定时", "每小时汇总"]
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    cooldown: Literal["30 分钟", "1 小时", "6 小时", "24 小时", "仅首次"]
    trigger: Literal["首次满足时", "每次满足时", "恢复正常时"]
    limit: int = Field(ge=1, le=1000)
    quiet: bool
    messageFields: list[str] | None = Field(default=None, max_length=24)
    # Explicitly approved public fields for the fixed group/robot recipients of this version.
    groupFields: list[str] | None = Field(default=None, max_length=24)
    body: str = Field(max_length=600)

    @model_validator(mode="after")
    def validate_config(self) -> Self:

        if self.k not in DATA or len(set(self.to)) != len(self.to):
            raise ValueError("invalid source or duplicate recipients")
        if self.account is not None and (
            not bound(self.account) or any(not a or len(a) > 128 for a in bound(self.account))
        ):
            raise ValueError("invalid boundary")
        if self.scope == "all":
            if self.selections:
                raise ValueError("unexpected selections")
        elif self.scope not in SCOPES[self.k] or not self.selections:
            raise ValueError("invalid monitoring scope")
        if self.groupFields is not None and (
            len(set(self.groupFields)) != len(self.groupFields)
            or not set(self.groupFields) <= DATA[self.k].keys()
        ):
            raise ValueError("invalid channel fields")
        if self.messageFields is not None and (
            len(set(self.messageFields)) != len(self.messageFields)
            or not set(self.messageFields) <= DATA[self.k].keys()
        ):
            raise ValueError("invalid message fields")
        labels = {"业务对象", "页面", "规则名称"} | {f.label for f in DATA[self.k].values()}
        if not set(TOKEN.findall(self.body)) <= labels:
            raise ValueError("invalid message variable")
        for target in self.to:
            if re.fullmatch(r"webhook:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", target):
                continue
            if target == "owner" and self.k == PMC:
                continue
            if not re.fullmatch(r"o[cu]_[a-zA-Z0-9_-]{8,128}", target):
                raise ValueError("invalid recipient")
        for c in self.conditions:
            field = DATA[self.k].get(c.key)
            if not field:
                raise ValueError("invalid page field")
            if field.choices:
                if (
                    c.op not in ("属于", "不属于")
                    or not isinstance(c.value, list)
                    or not c.value
                    or not set(c.value) <= set(field.choices.values())
                ):
                    raise ValueError("invalid choices")
            elif c.op not in OPS or isinstance(c.value, list):
                raise ValueError("invalid numeric condition")
        if self.k == TASK and self.trigger == "恢复正常时":
            raise ValueError("run events have no recovery")
        return self


def evaluate(spec: Spec, row: dict[str, Any]) -> bool | None:
    if row.get("admitted") is False:
        return False
    checks = []
    for c in spec.conditions:
        v = row.get(c.key)
        field = DATA[spec.k][c.key]
        if isinstance(c.value, list):
            label = field.choices.get(str(v).lower() if isinstance(v, bool) else str(v))
            if not label:
                return None
            checks.append((label in c.value) == (c.op == "属于"))
        elif (
            isinstance(v, (float, int, Decimal))
            and not isinstance(v, bool)
            and Decimal(str(v)).is_finite()
        ):
            checks.append(OPS[c.op](Decimal(str(v)), Decimal(str(c.value))))
        else:
            return None
    return all(checks) if spec.match == "全部满足" else any(checks)


def query_column_reference_issues() -> dict[str, list[str]]:
    """无 DB 的静态断言：4 条新 QUERY 的每个 alias.column 引用都在对应模型列里。

    F-01（2026-12-24）：products_launch_tracking 曾投影不存在的 t.data_coverage_json；
    用本函数逐项对 SQLAlchemy model.__table__.columns 断言，返回 {page: [缺失的 alias.column]}，
    空 dict 表示通过（允许的 pseudo 列由 scoped_source 生成，不在 QUERY 文本中）。
    """
    from app.modules.data_pages.models import LingxingStoreDimension
    from app.modules.new_products.models import (
        NewProductPerformanceCurrent,
        NewProductRegistry,
        NewProductTrackingCurrent,
    )
    from app.modules.sem_ads.models import WalmartSemPerformanceDaily
    from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot

    bindings = {
        "ads_sem_campaigns": {"d": WalmartSemPerformanceDaily, "s": LingxingStoreDimension},
        "sales_review_accelerator": {"d": ReviewAcceleratorSnapshot, "s": LingxingStoreDimension},
        "products_new_product_analysis": {
            "r": NewProductRegistry,
            "p": NewProductPerformanceCurrent,
        },
        "products_launch_tracking": {"r": NewProductRegistry, "t": NewProductTrackingCurrent},
    }
    issues: dict[str, list[str]] = {}
    for page, aliases in bindings.items():
        columns = {alias: set(model.__table__.columns.keys()) for alias, model in aliases.items()}
        refs = re.findall(r"\b([a-z][a-z0-9_]*)\.([a-z_][a-z0-9_]*)", QUERIES[page])
        for alias, column in sorted(set(refs)):
            if alias in columns and column not in columns[alias]:
                issues.setdefault(page, []).append(f"{alias}.{column}")
    return issues


QUERY_COLUMN_ISSUES = query_column_reference_issues()
assert not QUERY_COLUMN_ISSUES, QUERY_COLUMN_ISSUES
