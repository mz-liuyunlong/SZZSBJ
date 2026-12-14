"""WFS 待创建货件的持久记录（Rocky 2026-11-04 / 2026-12-08）。

* ``ops_wfs_creation_operations``：一次「确认创建」。点确认的人和时间就是 ``actor_uid`` /
  ``created_at``；没有单独的「待批准」（Rocky 2026-11-04 取消，2026-12-08 定运营按权限直接建）。
  快照 ``snapshot`` 记下当时的打包单、箱子分配、店铺默认值，之后重试 / 回查都只用快照。
* ``ops_wfs_creation_tickets``：一次确认里的一个计划货件（票）；``inbound_order_id`` 是我方单号
  = Walmart ``inboundOrderId``（``PMC-店铺码-日期-序号``），首次提交前分配，之后不变。
* ``ops_wfs_box_holds``：一票占住的每一个箱子（打包单 × 箱行 × 第几箱）；同一箱子只能被占一次
  （唯一约束），失败时删掉、箱子回到待创建。
* ``evt_wfs_creation_events``：只追加的操作记录。
"""

from datetime import datetime
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.modules.pmc_domestic.packing_models import J, now

OPERATION_STATES: Final = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "UNKNOWN", "PARTIAL")
TICKET_STATES: Final = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "UNKNOWN")


class WfsCreation(Base):
    __tablename__ = "ops_wfs_creation_operations"
    __table_args__ = (
        UniqueConstraint("source_account_ref", "idempotency_key"),
        CheckConstraint(
            "state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','UNKNOWN','PARTIAL')",
            name="wfs_creation_state",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"), index=True
    )
    source_account_ref: Mapped[str] = mapped_column(String(128), index=True)
    store_id: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(J)
    actor_uid: Mapped[str] = mapped_column(String(128))  # 点「确认创建」的人
    state: Mapped[str] = mapped_column(String(24), default="QUEUED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class WfsCreationTicket(Base):
    __tablename__ = "ops_wfs_creation_tickets"
    __table_args__ = (
        UniqueConstraint("operation_id", "number"),
        CheckConstraint("number > 0", name="wfs_ticket_number"),
        CheckConstraint(
            "state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','UNKNOWN')", name="wfs_ticket_state"
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    operation_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_wfs_creation_operations.id", ondelete="RESTRICT"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), default="QUEUED")
    allocation: Mapped[dict] = mapped_column(J)
    result: Mapped[dict] = mapped_column(J, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64))
    # 我方单号 = Walmart inboundOrderId（PMC-店铺码-日期-序号，同 8088）；首次提交前分配。
    inbound_order_id: Mapped[str | None] = mapped_column(String(40), unique=True)


class WfsBoxHold(Base):
    __tablename__ = "ops_wfs_box_holds"
    __table_args__ = (
        UniqueConstraint("box_line_id", "box_version", "box_ordinal"),
        CheckConstraint("box_version > 0 AND box_ordinal > 0", name="wfs_hold_positive"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    ticket_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_wfs_creation_tickets.id", ondelete="RESTRICT"), index=True
    )
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"), index=True
    )
    box_line_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_box_lines.id", ondelete="RESTRICT"), index=True
    )
    box_version: Mapped[int] = mapped_column(Integer)
    box_ordinal: Mapped[int] = mapped_column(Integer)


class WfsCreationEvent(Base):
    __tablename__ = "evt_wfs_creation_events"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    operation_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_wfs_creation_operations.id", ondelete="RESTRICT"), index=True
    )
    actor_uid: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(40))
    evidence: Mapped[dict] = mapped_column(J)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
