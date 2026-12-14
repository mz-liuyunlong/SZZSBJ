"""按「店铺 + 商品 ID」取 Listing 管理的商品信息（SKU / MSKU / 品名 / 负责人）的唯一入口。

口径同 Listing 管理页面（Rocky 2026-12-14，SEM 广告活动、评价加速器共用）：
- Listing 管理当前表同账号同店同商品 ID 只有一行（唯一约束）；
- 品名 = Listing 本地品名；负责人 = 产品管理（领星产品资料）里本地 SKU 的负责人，
  没有再用 Listing 负责人；
- 负责人筛选和显示用同一个口径（owner_keys）。

大批量（导出 5 万行）时 IN 列表分批查，避免 PostgreSQL 单条语句 65535 个参数的上限（#444 审核 P2）。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.modules.data_pages.models import ListingManagementCurrentMart
from app.modules.data_pages.store_names import DEFAULT_SOURCE_REF
from app.modules.sku_detail.models import LingxingSkuProductInfoCurrent

BATCH_SIZE: Final = 5_000
UNMATCHED: Final = "未匹配"


def chunks[T](items: Sequence[T], size: int | None = None) -> Iterator[Sequence[T]]:
    step = size or BATCH_SIZE
    for start in range(0, len(items), step):
        yield items[start : start + step]


def like_pattern(value: str) -> str:
    """包含匹配；用户输入里的 % _ \\ 当普通字符。"""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass(frozen=True, slots=True)
class ListingInfo:
    msku: str | None
    local_sku: str | None
    product_name: str | None
    owner: str | None


def _product_owner_subquery(source_account_ref: str) -> Any:
    product = LingxingSkuProductInfoCurrent
    return (
        select(
            func.btrim(product.lingxing_sku_code).label("sku"),
            func.max(func.nullif(func.btrim(product.owner_name), "")).label("owner"),
        )
        .where(product.source_account_ref == source_account_ref)
        .group_by(func.btrim(product.lingxing_sku_code))
        .subquery()
    )


def owner_keys(pattern: str, *, source_account_ref: str = DEFAULT_SOURCE_REF) -> Any:
    """负责人包含 pattern 的（店铺, 商品 ID）。负责人 = 产品管理负责人，没有再用 Listing 负责人：
    和显示同一个表达式（#444 审核 P3：不能「任一命中」，否则搜乙能搜出显示为甲的行）。"""
    listing = ListingManagementCurrentMart
    owners = _product_owner_subquery(source_account_ref)
    owner = func.coalesce(owners.c.owner, func.nullif(func.btrim(listing.owner_ref), ""))
    return (
        select(listing.store_id, listing.item_id)
        # 本地 SKU 为空 / 纯空格时不 join（同显示侧：没有本地 SKU 就不查产品负责人，#444 复审 P3）
        .outerjoin(owners, owners.c.sku == func.nullif(func.btrim(listing.local_sku), ""))
        .where(
            listing.source_account_ref == source_account_ref,
            owner.ilike(like_pattern(pattern), escape="\\"),
        )
    )


def product_owners(
    session: Session, local_skus: Iterable[str], *, source_account_ref: str = DEFAULT_SOURCE_REF
) -> dict[str, str]:
    """本地 SKU → 产品管理负责人（去空格；空的不返回）。分批查。"""
    skus = sorted({s.strip() for s in local_skus if s and s.strip()})
    product = LingxingSkuProductInfoCurrent
    out: dict[str, str] = {}
    for batch in chunks(skus):
        rows = session.execute(
            select(
                func.btrim(product.lingxing_sku_code),
                func.max(func.nullif(func.btrim(product.owner_name), "")),
            )
            .where(
                product.source_account_ref == source_account_ref,
                func.btrim(product.lingxing_sku_code).in_(list(batch)),
            )
            .group_by(func.btrim(product.lingxing_sku_code))
        ).all()
        out.update({sku: name for sku, name in rows if sku and name})
    return out


def listing_info(
    session: Session,
    keys: Iterable[tuple[str, str]],
    *,
    source_account_ref: str = DEFAULT_SOURCE_REF,
) -> dict[tuple[str, str], ListingInfo]:
    """（店铺, 商品 ID）→ Listing 管理里的 MSKU、本地 SKU、品名、负责人。

    对不上的键不在结果里。分批查。
    """
    wanted = sorted(set(keys))
    listing = ListingManagementCurrentMart
    rows: list[Any] = []
    for batch in chunks(wanted):
        rows.extend(
            session.execute(
                select(
                    listing.store_id,
                    listing.item_id,
                    listing.msku,
                    listing.local_sku,
                    listing.local_name,
                    listing.owner_ref,
                ).where(
                    listing.source_account_ref == source_account_ref,
                    tuple_(listing.store_id, listing.item_id).in_(list(batch)),
                )
            ).all()
        )
    owners = product_owners(
        session, (r.local_sku or "" for r in rows), source_account_ref=source_account_ref
    )
    result: dict[tuple[str, str], ListingInfo] = {}
    for row in rows:
        local = (row.local_sku or "").strip() or None
        result[(row.store_id, row.item_id)] = ListingInfo(
            msku=(row.msku or "").strip() or None,
            local_sku=local,
            product_name=(row.local_name or "").strip() or None,
            owner=owners.get(local or "") or ((row.owner_ref or "").strip() or None),
        )
    return result


__all__ = [
    "BATCH_SIZE",
    "UNMATCHED",
    "ListingInfo",
    "chunks",
    "like_pattern",
    "listing_info",
    "owner_keys",
    "product_owners",
]
