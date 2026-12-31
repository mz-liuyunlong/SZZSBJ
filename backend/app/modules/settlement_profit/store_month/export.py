"""导出一次读取正式列表的全部筛选行，沿用同一币种、排序和缺数口径。"""

from datetime import date
from decimal import Decimal
from functools import partial
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.settlement_profit.order_review.export import (
    EXPORT_MAX_ROWS,
    MONEY_STYLE,
    PERCENT_STYLE,
    Column,
    write_xlsx,
)
from app.modules.walmart_bills.fee_names import ITS_FEE_NAME

from . import service
from .paging import AMOUNTS, NATIVE, SORT_KEYS, PageRequest
from .schemas import ProfitRow
from .sources import SOURCE_REF

FIXED = ("store", "item", "sku")
TITLES = {
    "store": "店铺",
    "item": "ItemID",
    "sku": "SKU",
    "quantity": "件数",
    "sales": "销售额",
    "revenue": "销售收益",
    "income": "其他收入",
    "refund": "退款",
    "promotion": "促销折扣",
    "subsidy": "平台补贴",
    "commission": "佣金",
    "wfs_fee": "WFS 配送费",
    "return_fee": "退货费用",
    "tax": "代扣税",
    "mcf": "多渠道配送费",
    "storage": "仓储费",
    "transfer": ITS_FEE_NAME,
    "review": "评价加速器",
    "other_wfs": "其他 WFS 服务费",
    "disposal": "弃置/移除费用",
    "offsite": "站外广告",
    "sem": "站内 SEM",
    "platform": "其他平台费用",
    "sample": "样品费",
    "cost_usd": "货本",
    "company": "公司分摊费用",
    "net": "纯利",
    "net_margin": "纯利率",
    "profit_usd": "结算利润",
    "margin": "结算利润率",
}


class ProfitExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bill_month: date
    store_id: str | None = Field(None, pattern=r"^[0-9]{1,32}(,[0-9]{1,32})*$", max_length=600)
    period: str | None = Field(None, max_length=40)
    q: str | None = Field(None, max_length=128)
    hide_zero: bool = True
    currency: Literal["USD", "CNY"]
    sort_key: str | None = None
    sort_order: Literal["ascend", "descend"] | None = None
    columns: list[str] = Field(min_length=len(FIXED), max_length=len(TITLES))

    @model_validator(mode="after")
    def validate_selection(self):
        if (
            tuple(self.columns[: len(FIXED)]) != FIXED
            or len(set(self.columns)) != len(self.columns)
            or not set(self.columns) <= TITLES.keys()
        ):
            raise ValueError("列选择无效")
        if (self.sort_key is None) != (self.sort_order is None) or (
            self.sort_key is not None and self.sort_key not in SORT_KEYS
        ):
            raise ValueError("排序无效")
        return self


def scoped_stores(session: Session, actor: Principal, selected: str | None) -> list[str] | None:
    requested = selected.split(",") if selected else []
    repo = RbacRepository(session)
    sources = repo.resolve_business_scope(actor, scope_type="source_account")
    allowed = repo.resolve_business_scope(actor, scope_type="finance_store")
    if not sources.intersection({"*", SOURCE_REF}) or not allowed:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    if "*" in allowed:
        return requested or None
    if set(requested) - allowed or not all(v.isdecimal() for v in allowed):
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    return requested or sorted(allowed)


def cell(key: str, currency: str, row: ProfitRow) -> object:
    if key == "store":
        return row.store_name or row.store_id
    if key == "item":
        return row.item_id or f"未匹配 ItemID · {row.msku or ''}"
    if key == "sku":
        return row.sku
    if key == "quantity":
        return Decimal(row.quantity)
    if key == "sample" and "sample_fee_pending" in row.data_gaps:
        return None
    if key in NATIVE:
        raw = getattr(row, NATIVE[key] + "_" + currency.lower())
    elif key in ("margin", "net_margin"):
        if row.sales_revenue_usd is None:
            return None
        raw = row.profit_margin if key == "margin" else row.net_profit_margin
    else:
        display = row.display
        if display is None or (key == "subsidy" and not display.split):
            return None
        if key == "sem" and "sem" in row.data_gaps:
            return None
        raw = display.values.get(AMOUNTS.get(key, key))
    return Decimal(raw) if raw is not None else None


def column(key: str, currency: str) -> Column:
    style = MONEY_STYLE
    if key in FIXED or key == "quantity":
        style = 0
    elif key in ("margin", "net_margin"):
        style = PERCENT_STYLE
    return Column(TITLES[key], 26 if key in FIXED else 18, partial(cell, key, currency), style, key)


def workbook(
    session: Session, payload: ProfitExportRequest, stores: list[str] | None
) -> tuple[bytes, int]:
    result = service.summary(
        session,
        bill_month=payload.bill_month,
        store_ids=stores,
        period=payload.period,
        q=payload.q,
        hide_zero=payload.hide_zero,
        split_fees=True,
        income_view=True,
        platform_view=True,
        export_all=True,
        presentation=PageRequest(
            payload.currency, payload.sort_key, payload.sort_order == "descend"
        ),
    )
    if result.period_pending or result.store_profit_pending == "wfs_review_pending":
        raise service.StoreMonthError(409, "PROFIT_EXPORT_PENDING", "账期明细未齐，请核对后再导出")
    if result.total > EXPORT_MAX_ROWS:
        raise service.StoreMonthError(422, "PROFIT_EXPORT_LIMIT", "超过 5 万行，请缩小筛选范围")
    if not result.total:
        raise service.StoreMonthError(422, "PROFIT_EXPORT_EMPTY", "当前筛选没有可导出的商品")
    if len(result.items) != result.total:
        raise service.StoreMonthError(409, "PROFIT_EXPORT_PENDING", "商品明细未齐")
    columns = [column(k, payload.currency) for k in payload.columns]
    return write_xlsx("结算利润_" + payload.currency, columns, result.items), result.total
