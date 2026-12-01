"""全系统读店铺名称的唯一入口：只读领星店铺维表 dim_lingxing_stores（Rocky 2026-12-01）。

调用方不要从账单、费用表等业务表里取店铺名。维表里没有的店铺不在结果里，调用方显示店铺 ID
并标明「店铺维表无此店」，不要改用别处的名字兜底。
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.data_pages.models import LingxingStoreDimension

DEFAULT_SOURCE_REF = "primary"
MISSING_NOTE = "店铺维表无此店"


def store_names(
    session: Session,
    store_ids: Iterable[str],
    *,
    source_account_ref: str = DEFAULT_SOURCE_REF,
) -> dict[str, str]:
    """店铺 ID → 店铺名称。同一店铺在维表里有多行（不同平台编码）时取名称最大的一个，结果稳定。"""
    ids = sorted({i for i in store_ids if i})
    if not ids:
        return {}
    dim = LingxingStoreDimension
    rows = session.execute(
        select(dim.store_id, func.max(func.nullif(func.btrim(dim.store_name), "")))
        .where(dim.source_account_ref == source_account_ref, dim.store_id.in_(ids))
        .group_by(dim.store_id)
    ).all()
    return {store_id: name for store_id, name in rows if name}
