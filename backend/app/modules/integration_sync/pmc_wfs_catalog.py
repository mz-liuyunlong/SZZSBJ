"""Task-center catalog for the PMC WFS shipment board Lingxing syncs (PRP PR-1).

Both interfaces are created **disabled** (outbound off, config off, no schedule). Turning them
on is a separate deploy step; the intended schedule once enabled is twice a day after the
domestic-warehouse syncs (``PMC_WFS_SHIPMENT_SCHEDULE_CRONS``, UTC), shipments first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from app.integrations.lingxing.pmc_wfs_contracts import (
    PMC_WFS_MAX_PAGE_SIZE,
    WFS_SHIPMENT_LIST_ENDPOINT,
    WFS_SHIPPING_LIST_ENDPOINT,
)
from app.modules.pmc_wfs.lingxing_models import (
    SHIPPING_LIST_ITEMS_TABLE,
    SHIPPING_LIST_LOGISTICS_TABLE,
    SHIPPING_LISTS_TABLE,
    WFS_SHIPMENT_ITEMS_TABLE,
    WFS_SHIPMENTS_TABLE,
)

PmcWfsKind = Literal["shipment", "shipping_list"]


@dataclass(frozen=True, slots=True)
class PmcWfsSyncInterfaceSpec:
    kind: PmcWfsKind
    interface_key: str
    registry_interface_id: str
    display_name: str
    endpoint_path: str
    handler_key: str
    target_tables: tuple[str, ...]
    retention_policy_key: str
    request_kind: str = "offset_page"
    default_page_size: int = PMC_WFS_MAX_PAGE_SIZE
    # 近 366 天约 1.4k 张货件 / 0.8k 张发货单（2026-12-14 探测）；留足余量，超了就失败不截断
    default_max_pages: int = 100
    initial_outbound_enabled: bool = False
    schedule_enabled: bool = False


PMC_WFS_SHIPMENT_SYNC_SPEC: Final = PmcWfsSyncInterfaceSpec(
    kind="shipment",
    interface_key="wfsShipmentList",
    registry_interface_id="LX-C95DBD64F2A9",
    display_name="WFS 货件－领星货件列表同步",
    endpoint_path=WFS_SHIPMENT_LIST_ENDPOINT,
    handler_key="lingxing.pmc_wfs.shipment_list.v1",
    target_tables=(WFS_SHIPMENTS_TABLE, WFS_SHIPMENT_ITEMS_TABLE),
    retention_policy_key="lingxing-pmc-wfs-shipment-list-v1",
)
PMC_WFS_SHIPPING_LIST_SYNC_SPEC: Final = PmcWfsSyncInterfaceSpec(
    kind="shipping_list",
    interface_key="wfsShippingList",
    registry_interface_id="LX-C99E2D00C76D",
    display_name="WFS 货件－领星发货单同步",
    endpoint_path=WFS_SHIPPING_LIST_ENDPOINT,
    handler_key="lingxing.pmc_wfs.shipping_list.v1",
    target_tables=(SHIPPING_LISTS_TABLE, SHIPPING_LIST_ITEMS_TABLE, SHIPPING_LIST_LOGISTICS_TABLE),
    retention_policy_key="lingxing-pmc-wfs-shipping-list-v1",
)
PMC_WFS_SYNC_INTERFACE_SPECS: Final = (
    PMC_WFS_SHIPMENT_SYNC_SPEC,
    PMC_WFS_SHIPPING_LIST_SYNC_SPEC,
)
PMC_WFS_SPECS_BY_INTERFACE_KEY: Final[dict[str, PmcWfsSyncInterfaceSpec]] = {
    spec.interface_key: spec for spec in PMC_WFS_SYNC_INTERFACE_SPECS
}
# 开启时用（本 PR 不开）：国内仓 3,15 点、采购 4,16 点（UTC）之后，货件先、发货单紧跟
PMC_WFS_SHIPMENT_SCHEDULE_CRONS: Final[dict[str, str]] = {
    "wfsShipmentList": "10 5,17 * * *",
    "wfsShippingList": "30 5,17 * * *",
}
