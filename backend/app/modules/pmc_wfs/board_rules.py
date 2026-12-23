"""WFS 货件看板的规则与常量。

出处：PRPs/pmc-wfs-shipment-board-pr4.md §2；上位 PRPs/pmc-wfs-shipment-board.md §6.3～§6.5。

纯函数、无数据库：到仓日、地区、类型、可售日、产品分段。数字一律照抄上位设计（2026-09-25 规则，
2026-12-14 Rocky 对齐），第一版写成常量，页面「规则说明」只读显示同一份（``rules_snapshot``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final, Literal

Region = Literal["west", "central", "east"]
REGION_LABELS: Final = {"west": "美西", "central": "美中", "east": "美东"}

# 到港 → 到货周期（按渠道名关键字，先到先用）；只走美西的渠道 7 天；都不中按地区
PORT_TO_DELIVERY_BY_CHANNEL: Final = (
    ("美东直航", 12),
    ("美东限时达", 15),
    ("芝加哥", 18),
    ("休斯顿", 10),
    ("萨凡纳", 10),
)
PORT_TO_DELIVERY_WEST_ONLY_CHANNEL: Final = 7
PORT_TO_DELIVERY_BY_REGION: Final[dict[Region, int]] = {"west": 7, "central": 10, "east": 12}
# 航程（开船 → 到港，按渠道名关键字）；都不中 → 不走「实际开船 + 航程」这一档
VOYAGE_BY_CHANNEL: Final = (
    ("COSCO", 16),
    ("EMC", 16),
    ("美东限时达", 13),
    ("美东直航", 44),
    ("芝加哥", 13),
    ("休斯顿", 32),
)
CHANNEL_REGION_KEYWORDS: Final[tuple[tuple[Region, tuple[str, ...]], ...]] = (
    ("west", ("COSCO", "EMC", "洛杉矶", "LALB")),
    ("east", ("美东", "萨凡纳", "NY")),
    ("central", ("芝加哥", "休斯顿", "HOU")),
)
STATE_REGION: Final[dict[str, Region]] = {
    **{s: "west" for s in ("CA", "WA", "OR", "NV", "AZ", "UT")},
    **{
        s: "central"
        for s in (
            "TX",
            "IN",
            "MS",
            "AR",
            "LA",
            "IL",
            "KY",
            "OH",
            "MO",
            "TN",
            "WI",
            "MN",
            "KS",
            "OK",
            "CO",
        )
    },
    **{s: "east" for s in ("NJ", "PA", "FL", "GA", "NY", "VA", "NC", "SC", "MD", "MA", "CT")},
}
# FC 代码 → 州（PRP §2.4-3：用领星货件表里出现过的 FC 逐个填；表里没有的按地区未知处理，
# 页面计数提示，补表走小 PR）。比较时不分大小写。
FC_STATE: Final[dict[str, str]] = {
    "LAX2T": "CA",
    "IND2T": "IN",
    "IND3": "IN",
    "ORD1S": "IL",
    "DFW5S": "TX",
    "PHL5S": "PA",
    "MEM1S": "TN",
}
FALLBACK_DAYS: Final[dict[Region, int]] = {"west": 50, "central": 60, "east": 80}
UNKNOWN_REGION_AS: Final[Region] = "east"  # 地区未知按美东最长周期估（审核 P2-2）
SALEABLE_AFTER_ARRIVAL_DAYS: Final = 10
CLOSED_LOOKBACK_DAYS: Final = 180
REINBOUND_SIGN_WITHIN_DAYS: Final = 3
TEST_ORDER_PREFIXES: Final = ("PMC-TEST-", "PMC-E2E-")
# 成本计价流水「货件补货」：businessType 20 = Receipt 货件补货-SLO 入库（领星文档）；名字兜底
LISTING_BUSINESS_TYPES: Final = frozenset({"20"})
LISTING_BUSINESS_NAME: Final = "货件补货"
SHIPPED_LIST_STATUSES: Final = frozenset({"已发货", "已签收", "已完成"})
SEGMENTS: Final = ("overdue", "d0_15", "d16_30", "d31_60", "over_60", "no_date")
SEGMENT_LABELS: Final = {
    "overdue": "已过预计可售日未上架",
    "d0_15": "0～15 天",
    "d16_30": "16～30 天",
    "d31_60": "31～60 天",
    "over_60": "60 天以上",
    "no_date": "无预计日期",
}

StatusGroup = Literal["pending_details", "awaiting", "receiving", "closed", "cancelled", "other"]


def void_dispatch(status: str | None) -> bool:
    return (status or "").strip() in {"已作废", "作废"}


def dispatch_shipped(status: str | None, when: datetime | None) -> bool:
    # Only an absent status permits a date to serve as evidence of dispatch.
    if status is None:
        return when is not None
    return status.strip() in SHIPPED_LIST_STATUSES


def dispatch_time(
    status: str | None, actual: datetime | None, delivery: datetime | None
) -> datetime | None:
    when = actual or delivery
    return when if dispatch_shipped(status, when) else None


def dispatch_order(shipped: bool, when: datetime | None, code: str) -> tuple[bool, datetime, str]:
    # Compare the full timestamp before reducing to a business day for the board.
    return not shipped, when or datetime.max.replace(tzinfo=UTC), code


def status_group(status: str | None) -> StatusGroup:
    """领星货件状态（沃尔玛状态原文）→ 看板分组。"""
    value = (status or "").upper()
    if "CANCEL" in value:
        return "cancelled"
    if "CLOSED" in value:
        return "closed"
    if "RECEIV" in value:
        return "receiving"
    if "AWAITING" in value:
        return "awaiting"
    if "PENDING" in value:
        return "pending_details"
    return "other"


def is_its(fc_code: str | None) -> bool:
    """2026-09-23 定：fcName 后缀 T = ITS（中转仓）。"""
    return bool(fc_code) and fc_code.strip().upper().endswith("T")


def is_test_order(inbound_order_id: str | None) -> bool:
    return bool(inbound_order_id) and inbound_order_id.upper().startswith(TEST_ORDER_PREFIXES)


def _first(table, channel: str | None):
    for keyword, days in table:
        if channel and keyword.upper() in channel.upper():
            return days
    return None


def channel_region(channel: str | None) -> Region | None:
    for region, keywords in CHANNEL_REGION_KEYWORDS:
        if channel and any(k.upper() in channel.upper() for k in keywords):
            return region
    return None


def fc_region(fc_code: str | None) -> Region | None:
    state = FC_STATE.get((fc_code or "").strip().upper())
    return STATE_REGION.get(state) if state else None


def region_of(channel: str | None, fc_code: str | None) -> Region | None:
    """渠道关键字优先；都不中用 FC 所在州；还不行 = 未知（None）。"""
    return channel_region(channel) or fc_region(fc_code)


def port_to_delivery_days(channel: str | None, region: Region | None) -> tuple[int, bool]:
    """(天数, 地区未知)。渠道关键字 → 只走美西的渠道 → 地区 → 未知按美东。"""
    days = _first(PORT_TO_DELIVERY_BY_CHANNEL, channel)
    if days is not None:
        return days, False
    if channel_region(channel) == "west":
        return PORT_TO_DELIVERY_WEST_ONLY_CHANNEL, False
    if region is not None:
        return PORT_TO_DELIVERY_BY_REGION[region], False
    return PORT_TO_DELIVERY_BY_REGION[UNKNOWN_REGION_AS], True


def voyage_days(channel: str | None) -> int | None:
    return _first(VOYAGE_BY_CHANNEL, channel)


@dataclass(frozen=True, slots=True)
class ArrivalInputs:
    ship_date: date | None
    channel: str | None = None
    fc_code: str | None = None
    zhongyi_signed: date | None = None  # 主发货单（这一柜）的众壹签收
    walmart_signed: date | None = None  # 本货件自己的沃尔玛签收
    zhongyi_eta: date | None = None  # 众壹最新「预计美国时间 X 派送入仓」
    port_actual: date | None = None
    sail_actual: date | None = None
    port_eta: date | None = None
    lingxing_eta: date | None = None  # 领星发货单 arrival_time


@dataclass(frozen=True, slots=True)
class Arrival:
    date: date | None
    source: str
    region: Region | None
    region_unknown: bool


def arrival(inputs: ArrivalInputs) -> Arrival:
    """到仓日（上位 §6.3）：有实际取实际，否则按档取第一个有的。"""
    region = region_of(inputs.channel, inputs.fc_code)
    actual = [d for d in (inputs.zhongyi_signed, inputs.walmart_signed) if d is not None]
    if actual:
        first = min(actual)
        source = "zhongyi_signed" if first == inputs.zhongyi_signed else "walmart_signed"
        return Arrival(first, source, region, False)
    if inputs.zhongyi_eta is not None:
        return Arrival(inputs.zhongyi_eta, "zhongyi_eta", region, False)
    cycle, unknown = port_to_delivery_days(inputs.channel, region)
    if inputs.port_actual is not None:
        return Arrival(inputs.port_actual + timedelta(days=cycle), "port_actual", region, unknown)
    voyage = voyage_days(inputs.channel)
    if inputs.sail_actual is not None and voyage is not None:
        when = inputs.sail_actual + timedelta(days=voyage + cycle)
        return Arrival(when, "sail_actual", region, unknown)
    if inputs.port_eta is not None:
        return Arrival(inputs.port_eta + timedelta(days=cycle), "port_eta", region, unknown)
    eta = inputs.lingxing_eta
    if eta is not None and not (inputs.ship_date is not None and eta < inputs.ship_date):
        return Arrival(eta, "lingxing_eta", region, False)
    if inputs.ship_date is not None:
        if region is None:
            days = FALLBACK_DAYS[UNKNOWN_REGION_AS]
            return Arrival(
                inputs.ship_date + timedelta(days=days), "fallback_unknown_region", None, True
            )
        return Arrival(
            inputs.ship_date + timedelta(days=FALLBACK_DAYS[region]), "fallback", region, False
        )
    return Arrival(None, "none", region, region is None)


def segment(saleable: date | None, today: date) -> str:
    """产品分段（可售日 − 今天）：<0 / 0～15 / 16～30 / 31～60 / >60 / 无日期。"""
    if saleable is None:
        return "no_date"
    days = (saleable - today).days
    if days < 0:
        return "overdue"
    if days <= 15:
        return "d0_15"
    if days <= 30:
        return "d16_30"
    if days <= 60:
        return "d31_60"
    return "over_60"


def rules_snapshot() -> dict[str, object]:
    """给页面「规则说明」：只读显示同一份常量。"""
    return {
        "port_to_delivery_by_channel": [list(p) for p in PORT_TO_DELIVERY_BY_CHANNEL],
        "port_to_delivery_west_only_channel": PORT_TO_DELIVERY_WEST_ONLY_CHANNEL,
        "port_to_delivery_by_region": PORT_TO_DELIVERY_BY_REGION,
        "voyage_by_channel": [list(p) for p in VOYAGE_BY_CHANNEL],
        "channel_region_keywords": {r: list(k) for r, k in CHANNEL_REGION_KEYWORDS},
        "fc_state": FC_STATE,
        "fallback_days": FALLBACK_DAYS,
        "unknown_region_as": UNKNOWN_REGION_AS,
        "saleable_after_arrival_days": SALEABLE_AFTER_ARRIVAL_DAYS,
        "closed_lookback_days": CLOSED_LOOKBACK_DAYS,
        "reinbound_sign_within_days": REINBOUND_SIGN_WITHIN_DAYS,
        "test_order_prefixes": list(TEST_ORDER_PREFIXES),
        "segments": SEGMENT_LABELS,
    }
