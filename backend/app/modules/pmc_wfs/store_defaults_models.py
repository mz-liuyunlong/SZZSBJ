"""WFS 店铺设置：建 WFS 货件时自动带出的默认值（Rocky 2026-11-04 / 2026-12-08）。

* ``ref_wfs_store_creation_defaults``：一行 = 一个来源账号下的一家店铺；``store_id = "*"``
  那一行是「全部店铺通用」。店铺没有单独设置就沿用通用行，通用行也没有就用系统默认值。
* ``evt_wfs_settings_changes``：每次保存追加一条修改记录（改前 / 改后 / 原因 / 操作人），
  只追加不改。

这里不调用任何外部系统；默认值只在建货件时由本系统读出来带进创建请求。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")

# 「全部店铺通用」那一行的 store_id（领星店铺 ID 不会是它）。
COMMON_STORE: Final = "*"
TRANSPORTS: Final = ("LTL", "SMALL_PARCEL", "FTL")
CARRIER_OPTS: Final = ("own", "wm")
# 通用行也没保存时用的系统默认值（与 8088 建货件默认一致）。
SYSTEM_DEFAULTS: Final = {
    "transport": "LTL",
    "ship_date_offset": 15,
    "pallet_boxes": 16,
    "mixed_boxes": 0,
    "carrier_opt": "own",
    "its": False,
    "return_address": None,
}


def utc_now() -> datetime:
    return datetime.now(UTC)


class WfsStoreCreationDefaults(Base):
    __tablename__ = "ref_wfs_store_creation_defaults"
    __table_args__ = (
        CheckConstraint(
            "transport IN ('LTL','SMALL_PARCEL','FTL')", name="wfs_store_default_transport"
        ),
        CheckConstraint("carrier_opt IN ('own','wm')", name="wfs_store_default_carrier"),
        CheckConstraint(
            "ship_date_offset >= 0 AND pallet_boxes >= 1 AND mixed_boxes >= 0",
            name="wfs_store_default_numbers",
        ),
    )

    source_account_ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    transport: Mapped[str] = mapped_column(String(16), nullable=False)
    ship_date_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    pallet_boxes: Mapped[int] = mapped_column(Integer, nullable=False)
    mixed_boxes: Mapped[int] = mapped_column(Integer, nullable=False)
    carrier_opt: Mapped[str] = mapped_column(String(8), nullable=False)
    its: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    return_address: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    updated_by: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class WfsSettingsChange(Base):
    __tablename__ = "evt_wfs_settings_changes"
    __table_args__ = (
        CheckConstraint("entity IN ('creation_defaults')", name="wfs_settings_change_entity"),
        Index("ix_wfs_settings_change_time", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    entity: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_key: Mapped[str] = mapped_column(String(128), nullable=False)
    before_json: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    after_json: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
