"""「未设单价」提醒（Rocky 2026-11-05）。

现在：维护人（packing-materials-manage）每次打开仓库打包页看到横幅，可关到当天，第二天再提醒，
直到全部补价。系统还没有能真正发出去的通知渠道（顶部铃铛是演示数据），所以不建定时任务。
上线后：在「设置」里配飞书 / 钉钉渠道，由那边每天调 ``unpriced_materials()`` 取同一份清单发出去；
本模块只负责收集，不发送。
"""

from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.pmc_domestic.packing_models import PackingOrder
from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_domestic.warehouse_models import (
    PackingBoxLine,
    PackingBoxSet,
    PackingMaterial,
    PackingMaterialPrice,
)
from app.modules.pmc_domestic.warehouse_schemas import UnpricedMaterialRead, UnpricedMaterials

SHANGHAI = ZoneInfo("Asia/Shanghai")


def unpriced_materials(session: Session) -> UnpricedMaterials:
    """启用中、一条单价都没有的耗材，以及每个用到它的打包单数。

    一个函数，页面横幅和以后的推送共用。
    """
    priced = select(PackingMaterialPrice.material_id)
    materials = list(
        session.scalars(
            select(PackingMaterial)
            .where(PackingMaterial.is_active.is_(True), PackingMaterial.id.not_in(priced))
            .order_by(PackingMaterial.created_at)
        )
    )
    if not materials:
        return UnpricedMaterials(items=[], total=0)
    ids = [m.id for m in materials]
    orders: dict = defaultdict(set)
    for carton, bag, mode, order_id in session.execute(
        select(
            PackingBoxLine.carton_material_id,
            PackingBoxLine.bag_material_id,
            PackingBoxLine.packaging_mode,
            PackingBoxSet.order_id,
        )
        .join(PackingBoxSet, PackingBoxSet.id == PackingBoxLine.box_set_id)
        .where(
            (
                (PackingBoxLine.carton_material_id.in_(ids))
                & (PackingBoxLine.packaging_mode == "replaced")
            )
            | PackingBoxLine.bag_material_id.in_(ids)
        )
    ):
        if mode == "replaced" and carton in ids:
            orders[carton].add(order_id)
        if bag in ids:
            orders[bag].add(order_id)
    names = user_names(session, (m.created_by for m in materials))
    pks = dict(
        session.execute(
            select(PackingOrder.id, PackingOrder.pk).where(
                PackingOrder.id.in_(
                    [m.created_from_order_id for m in materials if m.created_from_order_id]
                )
            )
        ).all()
    )
    today = datetime.now(SHANGHAI).date()
    items = [
        UnpricedMaterialRead(
            id=m.id,
            kind=m.kind,
            spec=m.spec,
            source=m.source,
            created_by_name=names.get(m.created_by, m.created_by) if m.created_by else None,
            created_at=m.created_at,
            created_from_order_pk=pks.get(m.created_from_order_id),
            days_waiting=(today - m.created_at.astimezone(SHANGHAI).date()).days,
            orders=len(orders[m.id]),
        )
        for m in materials
    ]
    return UnpricedMaterials(items=items, total=len(items))
