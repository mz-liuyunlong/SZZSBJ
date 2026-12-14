"""销售 → 评价加速器导出列（Rocky 2026-12-14）：列名、列序和页面一致；
共用流程见 finance_export.common。

页面的两行格拆成单独的列；商品 ID、MSKU 写文字，售价写数字（美元）；时间按北京时间。
"""

from __future__ import annotations

from typing import Final

from app.modules.finance_export.common import MONEY_STYLE, Column, beijing_time
from app.modules.review_accelerator.service import SnapshotRow

PAGE_KEY: Final = "sales_review_accelerator"
VIEW_PERMISSION: Final = "page:sales:review-accelerator:view"
EXPORT_PERMISSION: Final = "action:sales:review-accelerator:export"
UNMATCHED: Final = "未匹配"

STATUS_TEXT: Final[dict[str, str]] = {
    "ENROLLED": "报名中",
    "COMPLETED": "已完成",
    "EXPIRED": "已过期",
    "UNENROLLED": "已退出",
    "CANCELLED": "已取消",
}


def status_text(value: str | None) -> str:
    return STATUS_TEXT.get(value or "", value or "")


def _matched(value: str | None, row: SnapshotRow) -> str | None:
    return value if row.matched else UNMATCHED


def columns() -> list[Column]:
    return [
        Column("快照日", 12, lambda r: r.snapshot_date.isoformat()),
        Column("商品 ID", 14, lambda r: r.item_id),
        Column("品名", 30, lambda r: _matched(r.product_name, r)),
        Column("SKU", 14, lambda r: r.local_sku),
        Column("MSKU", 18, lambda r: r.msku),
        Column("店铺", 22, lambda r: r.store_name or f"{r.store_id}（店铺维表无此店）"),
        Column("负责人", 12, lambda r: _matched(r.owner, r)),
        Column("报名状态", 10, lambda r: status_text(r.status)),
        Column("报名时间（北京）", 17, lambda r: beijing_time(r.enrolled_at)),
        Column("近 7 天新增评论", 12, lambda r: r.reviews_collected),
        Column("快照日售价（USD）", 14, lambda r: r.price, MONEY_STYLE),
    ]
