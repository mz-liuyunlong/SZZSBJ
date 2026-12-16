"""SEM 两个页面的导出列（Rocky 2026-12-14）：列名、列序和页面一致。

共用流程见 finance_export.common。

- SEM 广告活动：一行 = 时间 × 店铺 × 广告活动 × 商品 ID；商品信息照 Listing 管理的格式拆成
  商品 ID / 品名、SKU / MSKU、店铺 / 负责人六列；Listing 对不上的品名、负责人写「未匹配」。
- SEM 账单：一行 = 时间 × 店铺，列同页面。
金额列标币种（USD / CNY），换不了汇率的金额留空（同页面的「—」）。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from app.modules.finance_export.common import EXPORT_MAX_ROWS, MONEY_STYLE, Column
from app.modules.sem_ads.service import (
    BillingSummaryRow,
    CampaignItemRow,
    Currency,
    Granularity,
)

CAMPAIGNS_PAGE_KEY: Final = "ads_sem_campaigns"
BILLING_PAGE_KEY: Final = "ads_sem_billing"
CAMPAIGNS_EXPORT: Final = "action:ads:sem-campaigns:export"
BILLING_EXPORT: Final = "action:ads:sem-billing:export"
UNMATCHED: Final = "未匹配"


def period_text(value: object, granularity: Granularity) -> str:
    """同页面 periodText：按日原样；按周「起始日 起一周」；按月 YYYY-MM；按年 YYYY。"""
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    if granularity == "month":
        return text[:7]
    if granularity == "year":
        return text[:4]
    if granularity == "week":
        return f"{text} 起一周"
    return text


def _percent(value: Decimal | None) -> Decimal | None:
    return None if value is None else (value * 100).quantize(Decimal("0.01"))


def _store(store_id: str, store_name: str | None) -> str:
    return store_name or f"{store_id}（店铺维表无此店）"


def campaign_columns(granularity: Granularity, currency: Currency) -> list[Column]:
    def matched(value: str | None, row: CampaignItemRow) -> str | None:
        return value if row.matched else UNMATCHED

    return [
        Column("时间", 14, lambda r: period_text(r.period, granularity)),
        Column("店铺", 22, lambda r: _store(r.store_id, r.store_name)),
        Column("负责人", 12, lambda r: matched(r.owner, r)),
        Column("广告活动", 36, lambda r: r.campaign_name),
        Column("广告活动 ID", 14, lambda r: r.campaign_id),
        Column("商品 ID", 14, lambda r: r.item_id),
        Column("品名", 30, lambda r: matched(r.product_name, r)),
        Column("SKU", 14, lambda r: r.local_sku),
        Column("MSKU", 18, lambda r: r.msku),
        Column("展示", 10, lambda r: r.metrics.impressions),
        Column("点击", 8, lambda r: r.metrics.clicks),
        Column("点击率（%）", 10, lambda r: _percent(r.metrics.ctr)),
        Column(f"花费（{currency}）", 12, lambda r: r.metrics.ad_spend, MONEY_STYLE),
        Column(f"销售额（{currency}）", 12, lambda r: r.metrics.sales, MONEY_STYLE),
        Column("ROAS", 8, lambda r: r.metrics.roas),
    ]


def billing_columns(granularity: Granularity, currency: Currency) -> list[Column]:
    def money(title: str, attr: str) -> Column:
        return Column(f"{title}（{currency}）", 13, lambda r: getattr(r, attr), MONEY_STYLE)

    rows: list[Column] = [
        Column("时间", 14, lambda r: period_text(r.period, granularity)),
        Column("店铺", 22, lambda r: _store(r.store_id, r.store_name)),
        money("账单扣费", "bill_charge"),
        money("账单返还", "bill_refund"),
        money("净额", "bill_net"),
        money("接口扣费", "api_charge"),
        money("接口返还", "api_refund"),
        money("扣费差额", "charge_diff"),
        money("返还差额", "refund_diff"),
    ]
    return rows


__all__ = [
    "EXPORT_MAX_ROWS",
    "BILLING_EXPORT",
    "BILLING_PAGE_KEY",
    "BillingSummaryRow",
    "CAMPAIGNS_EXPORT",
    "CAMPAIGNS_PAGE_KEY",
    "billing_columns",
    "campaign_columns",
]
