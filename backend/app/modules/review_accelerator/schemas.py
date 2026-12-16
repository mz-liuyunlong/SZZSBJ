"""销售 → 评价加速器接口的返回结构（只读）。金额是美元。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel


class ReviewAccRowRead(BaseModel):
    """一行 = 快照日 × 店铺 × 商品。matched = false：Listing 管理里对不上（品名、
    负责人写「未匹配」）。"""

    snapshot_date: date
    store_id: str
    store_name: str | None
    item_id: str
    matched: bool
    msku: str | None
    local_sku: str | None
    product_name: str | None
    owner: str | None
    status: str | None
    enrolled_at: datetime | None
    reviews_collected: int | None
    price_usd: Decimal | None


class ReviewAccListData(BaseModel):
    page: int
    page_size: int
    total: int
    rows: list[ReviewAccRowRead]


class ReviewAccSummaryRead(BaseModel):
    latest_snapshot_date: date | None
    enrolled_items: int
    week_new_reviews: int
    month: str
    month_new_reviews: int
    month_fee_usd: Decimal


class ReviewAccStoreRead(BaseModel):
    store_id: str
    store_name: str | None


class ReviewAccOptionsRead(BaseModel):
    stores: list[ReviewAccStoreRead]
    statuses: list[str]
