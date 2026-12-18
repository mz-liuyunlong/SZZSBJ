from dataclasses import dataclass
from typing import Final, Literal

from app.integrations.lingxing.client import LingxingEndpoint

RequestKind = Literal["offset_page"]


@dataclass(frozen=True, slots=True)
class WfsSyncInterfaceSpec:
    interface_key: str
    display_name: str
    endpoint_path: LingxingEndpoint
    request_kind: RequestKind
    handler_key: str
    target_table: str
    retention_policy_key: str
    default_page_size: int
    default_max_pages: int
    initial_outbound_enabled: bool = False
    schedule_enabled: bool = False


WFS_SETTLEMENT_SYNC_SPEC: Final = WfsSyncInterfaceSpec(
    interface_key="wfsProfitOrder",
    display_name="WFS 结算费用同步",
    endpoint_path="/basicOpen/multiplatform/profit/report/order",
    request_kind="offset_page",
    handler_key="lingxing.wfs.profit_order.v1",
    target_table="fact_walmart_wfs_fee_actual",
    retention_policy_key="lingxing-wfs-profit-order-v1",
    default_page_size=20,
    default_max_pages=500,
)

# Keep the task key and retention policy stable, but require a versioned catalog
# transition before any new endpoint can receive traffic.
WFS_SETTLEMENT_V2_SPEC: Final = WfsSyncInterfaceSpec(
    interface_key=WFS_SETTLEMENT_SYNC_SPEC.interface_key,
    display_name=WFS_SETTLEMENT_SYNC_SPEC.display_name,
    endpoint_path="/basicOpen/finance/settlement/profitList",
    request_kind="offset_page",
    handler_key="lingxing.wfs.profit_order.v2",
    target_table=WFS_SETTLEMENT_SYNC_SPEC.target_table,
    retention_policy_key=WFS_SETTLEMENT_SYNC_SPEC.retention_policy_key,
    default_page_size=20,
    default_max_pages=500,
)
