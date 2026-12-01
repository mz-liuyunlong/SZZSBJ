"""任务中心目录：沃尔玛 SEM 同步（扣费记录 + 效果报表，PR-SEM-1，Rocky 2026-12-01）。

走 V4 通用签名通道（call_walmart），不经领星。登记后接口可用、配置关闭、定时关闭：
打开同步、改每天几点跑，都在任务中心页面上做（Rocky 2026-12-01：阈值要能调整）。
补历史 = 任务中心的「补数据」，窗口就是要补的效果报表日期范围；扣费记录每次都是全量。
"""

from dataclasses import dataclass
from typing import Final

WALMART_SEM_PROVIDER: Final = "walmart"
WALMART_SEM_SOURCE_REF: Final = "walmart-sem"


@dataclass(frozen=True, slots=True)
class WalmartSemSyncSpec:
    interface_key: str
    display_name: str
    method: str
    endpoint_path: str
    request_kind: str
    handler_key: str
    retention_policy_key: str
    default_page_size: int
    default_max_pages: int


WALMART_SEM_SYNC_SPEC: Final = WalmartSemSyncSpec(
    interface_key="walmartSemAds",
    display_name="沃尔玛 SEM 广告同步（扣费记录 + 效果报表）",
    method="POST",
    endpoint_path="/v3/advertising/sem/billing-history",
    request_kind="offset_page",
    handler_key="walmart.sem_ads.v1",
    retention_policy_key="walmart-sem-ads-v1",
    default_page_size=200,
    default_max_pages=20,
)

# 打开定时后的建议值：每天 3 次（Rocky 2026-12-01），上海时间 09:17 / 17:17 / 01:17（cron 按 UTC）。
# 任务中心里可以改；整点前后错开 17 分钟，避开别的整点任务。
WALMART_SEM_SCHEDULE_CRON: Final = "17 1,9,17 * * *"
