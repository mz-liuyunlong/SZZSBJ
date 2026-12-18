"""店铺级项目审不审（SP-2，导师回复 44，照方案 v0.7 §2 表「审不审」列）。

- 待审：评价加速器、WFS 费用返还、调拨费、没有订单号落到店铺级的多渠道配送费；
- 不审（auto）：仓储费；其他 WFS 服务费（这里只展示，明细在 WFS 费用明细板块审）；
- 两种待指定不走审核，走「指定商品」（调整记录本身走初审 / 终审）。
"""

from __future__ import annotations

from typing import Final

NEEDS_REVIEW: Final[frozenset[str]] = frozenset(
    {"review_accelerator", "discount_back", "transfer_fee", "mcf"}
)


def needs_review(source_kind: str) -> bool:
    return source_kind in NEEDS_REVIEW


def initial_review_status(source_kind: str) -> str:
    """新写入的店铺级项目的审核状态。"""
    return "pending" if needs_review(source_kind) else "auto"
