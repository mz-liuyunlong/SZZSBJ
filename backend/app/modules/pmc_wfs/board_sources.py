"""WFS 货件看板的外部来源适配（PRP PR-4 §0「来源适配」，审核 P3-1）。

PR-4 先于 PR-2（沃尔玛入库货件）和 PR-3（众壹）做：这两类来源在这里各有一个实现，没接入时返回
``not_connected``、不给任何数据，看板按上位设计 §11 降级照常发布。PR-2 / PR-3 合并时各自把
``SOURCES`` 里自己那一项换成真实实现（读自己的表）、把同步成功钩到「排一次计算」，看板代码不用改。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol

from sqlalchemy.orm import Session

SourceState = Literal["not_connected", "ok", "failed", "stale"]


@dataclass(frozen=True, slots=True)
class SourceStatus:
    state: SourceState
    last_sync_at: datetime | None = None
    last_error: str | None = None

    def as_json(self) -> dict[str, object]:
        return {
            "state": self.state,
            "last_sync_at": self.last_sync_at.isoformat() if self.last_sync_at else None,
            "last_error": self.last_error,
        }


@dataclass(frozen=True, slots=True)
class WalmartShipmentFacts:
    signed: date | None = None  # actualDeliveryDate（北京日期）
    declared_qty: int | None = None  # 沃尔玛申报（§6.5 条件 ②）
    item_received_qty: int | None = None  # 沃尔玛商品行已收合计（§6.5 条件 ②）


@dataclass(frozen=True, slots=True)
class ZhongyiFacts:
    signed: date | None = None
    eta_delivery: date | None = None
    port_actual: date | None = None
    sail_actual: date | None = None
    port_eta: date | None = None
    channel: str | None = None


class WalmartSource(Protocol):
    def status(self, session: Session) -> SourceStatus: ...

    def shipments(
        self, session: Session, keys: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], WalmartShipmentFacts]:
        """键 = (store_id, shipment_id)。"""
        ...


class ZhongyiSource(Protocol):
    def status(self, session: Session) -> SourceStatus: ...

    def shipping_lists(self, session: Session, codes: Iterable[str]) -> dict[str, ZhongyiFacts]:
        """键 = 领星发货单号（一柜）。"""
        ...


class NotConnectedWalmart:
    """PR-2（沃尔玛入库货件同步）合并前：没有签收日、没有沃尔玛申报 / 已收。"""

    def status(self, session: Session) -> SourceStatus:
        return SourceStatus("not_connected")

    def shipments(self, session, keys):  # noqa: ANN001, ANN201
        return {}


class NotConnectedZhongyi:
    """PR-3（众壹）合并前：没有柜的签收 / 预计入仓 / 船期。"""

    def status(self, session: Session) -> SourceStatus:
        return SourceStatus("not_connected")

    def shipping_lists(self, session, codes):  # noqa: ANN001, ANN201
        return {}


@dataclass(slots=True)
class BoardSources:
    walmart: WalmartSource
    zhongyi: ZhongyiSource


# 唯一的登记处：PR-2 / PR-3 在这里换成真实实现
SOURCES = BoardSources(walmart=NotConnectedWalmart(), zhongyi=NotConnectedZhongyi())
