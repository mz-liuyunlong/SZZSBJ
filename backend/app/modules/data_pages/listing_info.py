"""按「店铺 + 商品 ID」取 Listing 管理的商品信息（SKU / MSKU / 品名 / 负责人）的唯一入口。

口径同 Listing 管理页面（Rocky 2026-12-14，SEM 广告活动、评价加速器共用）：
- Listing 管理当前表同账号同店同商品 ID 只有一行（唯一约束）；
- 品名 = Listing 本地品名；负责人 = 产品管理（领星产品资料）里本地 SKU 的负责人，只取这一个，
  产品管理里没有就为空，不再用 Listing 表自己的 owner_ref 兜底（Rocky 2026-12-16：新系统的产品管理
  负责人就是 Listing 的负责人，两边不一致说明 Listing 拉取有问题，不能拿来兜底；#444 刘云龙 P2-1）；
- 负责人筛选和显示用同一个口径（owner_keys）；
- 按 SKU 搜：报表 / 快照自带的 SKU、Listing 的 MSKU、本地 SKU 都认（sku_keys，#444 刘云龙 P2-2）。

大批量（导出 5 万行）时 IN 列表分批查，避免 PostgreSQL 单条语句 65535 个参数的上限（#444 审核 P2）。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import func, or_, select, tuple_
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
    """负责人包含 pattern 的（店铺, 商品 ID）。负责人 = 产品管理负责人（只取这一个），
    和显示同一个口径；没有本地 SKU、或产品管理里没有负责人的商品搜不到。"""
    listing = ListingManagementCurrentMart
    owners = _product_owner_subquery(source_account_ref)
    return (
        select(listing.store_id, listing.item_id)
        .join(owners, owners.c.sku == func.nullif(func.btrim(listing.local_sku), ""))
        .where(
            listing.source_account_ref == source_account_ref,
            owners.c.owner.ilike(like_pattern(pattern), escape="\\"),
        )
    )


def sku_keys(value: str, *, source_account_ref: str = DEFAULT_SOURCE_REF) -> Any:
    """Listing 管理里 MSKU 或本地 SKU 等于 value（去空格、不分大小写）的（店铺, 商品 ID）。
    页面显示的是 Listing 的 MSKU / 本地 SKU，复制它们来搜要能搜到（#444 刘云龙 P2-2）。"""
    listing = ListingManagementCurrentMart
    wanted = value.strip().lower()
    return select(listing.store_id, listing.item_id).where(
        listing.source_account_ref == source_account_ref,
        or_(
            func.lower(func.btrim(listing.msku)) == wanted,
            func.lower(func.btrim(listing.local_sku)) == wanted,
        ),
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
            owner=owners.get(local or ""),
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
    "sku_keys",
]
