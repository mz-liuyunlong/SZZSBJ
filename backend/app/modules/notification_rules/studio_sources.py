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
    initial: int = 0
    op: str = "大于"


def num(label: str, unit: str, sample: int, threshold: int, op: str = "大于") -> Parameter:
    return Parameter(label=label, unit=unit, sample=sample, initial=threshold, op=op)


def enum(label: str, **choices: str) -> Parameter:
    return Parameter(label=label, choices=choices, sample=next(iter(choices.values())), op="属于")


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
    },
    "products_listing_management": {
        "wfs_available_quantity": num("WFS可售库存", "件", 6, 10, "小于"),
        "inbound_quantity": num("在途数量", "件", 12, 15, "小于"),
        "sales_7d": num("近7天销量", "件", 40, 20),
        "available_quantity": num("可用库存", "件", 12, 10),
        "sales_14d": num("近14天销量", "件", 12, 10),
        "sales_30d": num("近30天销量", "件", 12, 10),
    },
    "sales_daily_sales": {
        "sales_amount": num("日销售额", "USD", 840, 1000, "小于"),
        "order_count": num("订单量", "单", 36, 50, "小于"),
        "sales_qty": num("销量", "件", 57, 60, "小于"),
        "return_qty": num("退货数量", "件", 12, 10),
        "gross_sales_qty": num("毛销量", "件", 12, 10),
        "gross_order_count": num("毛订单量", "单", 12, 10),
        "wfs_available_quantity": num("WFS可售库存", "件", 12, 10),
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
 (store_attributed AND stage_code IN ('S2','S3','S4')
 AND overdue_days>0) AS admitted FROM dws_purchase_board WHERE source_account_ref=:account
 AND (overdue_days=0 OR due_date+overdue_days=(calculated_at AT TIME ZONE 'UTC')::date)""",
    TASK: """SELECT id::text AS obj,interface_key AS label,finished_at AS observed,status,
 interface_key,extract(epoch FROM finished_at-started_at)/60 AS elapsed,
 work_items_total,work_items_failed,work_items_succeeded,records_seen,records_written
 FROM gov_integration_sync_runs WHERE source_account_ref=:account AND provider='lingxing'
 AND status IN ('failed','succeeded') AND interface_key IN
 ('purchasePlanList','purchaseOrderList','purchaseReceiptOrderList')""",
    "products_listing_management": """SELECT
 jsonb_build_array(store_id,item_id)::text AS obj,
 concat_ws(' / ',store_name,coalesce(msku,item_id)) AS label, calculated_at AS observed,
 wfs_available_quantity,inbound_quantity,sales_7d,available_quantity,sales_14d,sales_30d,
 store_id,store_name,local_sku,average_rating,review_count FROM mart_listing_management_current
 WHERE source_account_ref=:account""",
    "sales_daily_sales": """SELECT
 jsonb_build_array(business_date_la,store_id,item_id)::text AS obj,
 concat_ws(' / ',business_date_la,store_id,item_id) AS label, calculated_at AS observed,
 store_id,store_name,local_sku,sales_amount,order_count,sales_qty,return_qty,
 gross_sales_qty,gross_order_count,wfs_available_quantity FROM mart_daily_sales_item_day
 WHERE source_account_ref=:account AND sales_currency_code='USD'
 AND business_date_la IN (:business_day,:previous_day)""",
    "sales_order_profit": """SELECT
 jsonb_build_array(business_date_la,local_sku)::text AS obj,
 concat_ws(' / ',business_date_la,local_sku) AS label,calculated_at AS observed,
 local_sku,gross_profit_amount,sales_amount,refund_amount,
 sales_qty,order_count,return_qty,store_count,item_count FROM mart_order_profit_sku_day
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
 p.clearance_price_usd,p.package_volume_cuft
 FROM dws_product_management_pricing_current p JOIN dwd_lingxing_sku_identity_index i
 ON p.identity_id=i.id WHERE i.source_account_ref=:account AND i.is_active""",
}
INVENTORY = "warehouse_inventory_alert"
LISTING = "products_listing_management"
DATA[INVENTORY] = DATA[LISTING].copy()
QUERIES[INVENTORY] = QUERIES[LISTING]
DATA[LISTING].update(
    average_rating=num("平均评分", "分", 3, 4, "小于"), review_count=num("评论数", "条", 24, 20)
)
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
