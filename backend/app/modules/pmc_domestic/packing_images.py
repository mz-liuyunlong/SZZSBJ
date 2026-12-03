"""产品主图（打印打包单用，Rocky 2026-11-05）：和产品管理页同一张图，只读，不另存。

来源：打包单 SKU + 来源账号对应的领星产品资料当前快照（``LingxingSkuProductInfoCurrent``，
和「单品包装 / 毛重」用的是同一条），取该快照的主图（``is_primary``，没有就取第一张）。
有缓存好的缩略图时给同源签名地址（``MediaAssetReadService``，有有效期，只用于当场打印）；
没有时给领星原图地址。对不上或有歧义（同 SKU 多条）时为空，打印出来是空框。
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.media_assets.read_service import MediaAssetReadService
from app.modules.sku_detail.models import LingxingSkuProductImage


def primary_images(session: Session, snapshot_ids: set[UUID]) -> dict[UUID, str]:
    """source_snapshot_id → image url."""
    if not snapshot_ids:
        return {}
    chosen: dict[UUID, LingxingSkuProductImage] = {}
    for image in session.scalars(
        select(LingxingSkuProductImage)
        .where(LingxingSkuProductImage.source_snapshot_id.in_(snapshot_ids))
        .order_by(
            LingxingSkuProductImage.source_snapshot_id,
            LingxingSkuProductImage.is_primary.desc().nulls_last(),
            LingxingSkuProductImage.ordinal,
        )
    ):
        chosen.setdefault(image.source_snapshot_id, image)
    if not chosen:
        return {}
    try:
        signed = MediaAssetReadService.from_runtime(session).urls_for_source_images(
            [image.id for image in chosen.values()]
        )
    except Exception:  # noqa: BLE001 - media cache is optional; fall back to the source url
        signed = {}
    return {
        snapshot: signed[image.id].thumbnail_url if image.id in signed else image.pic_url
        for snapshot, image in chosen.items()
    }
