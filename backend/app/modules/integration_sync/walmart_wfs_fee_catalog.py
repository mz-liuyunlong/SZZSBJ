"""任务中心目录：沃尔玛 WFS 费用报表自动拉取（WF-1，2026-12-12）。

只走店铺子服务器线路（刘云龙终审 #427，``wfs_fees.report_sync.store_route``），不经领星。
登记后接口可用、配置关闭、定时关闭；
打开同步、打开定时都在任务中心页面上做，上线步骤见 docs/runbooks/finance-wfs-fee-report-sync.md。
每次运行只排期、挑出到点的步骤投 Celery（wfs_fees.report_step），本身不调沃尔玛，几秒结束。
"""

from dataclasses import dataclass
from typing import Final

WALMART_WFS_FEE_PROVIDER: Final = "walmart"
WALMART_WFS_FEE_SOURCE_REF: Final = "walmart-wfs-fee-reports"


@dataclass(frozen=True, slots=True)
class WalmartWfsFeeSyncSpec:
    interface_key: str
    display_name: str
    method: str
    endpoint_path: str
    request_kind: str
    handler_key: str
    retention_policy_key: str
    default_page_size: int
    default_max_pages: int


WALMART_WFS_FEE_SYNC_SPEC: Final = WalmartWfsFeeSyncSpec(
    interface_key="walmartWfsFeeReports",
    display_name="沃尔玛 WFS 费用报表自动拉取（结算报表 + 仓储费报表）",
    method="POST",
    endpoint_path="/v3/reports/reportRequests",
    # 任务中心只认 offset_page / id_batch_page（库里有约束）；本任务不分页，照 SEM 用 offset_page
    request_kind="offset_page",
    handler_key="walmart.wfs_fee_reports.v2",
    retention_policy_key="walmart-wfs-fee-reports-v2",
    default_page_size=1,
    default_max_pages=1,
)

# 每 5 分钟扫一次（排期每天第一次扫到时写，之后幂等）；任务中心里可以改
WALMART_WFS_FEE_SCHEDULE_CRON: Final = "*/5 * * * *"
# 一轮最多投几步：任务中心配置的 batch_size，没填用这个（导师回复 21 第 3 条：并发数的一半；
# 生产 integration 队列 worker 并发 1，取 1）
WALMART_WFS_FEE_DEFAULT_STEPS: Final = 1
