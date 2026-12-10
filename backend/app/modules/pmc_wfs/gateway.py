"""Explicit external-operation port. No mock or write-enabled fallback in application code.

``get_creation_gateway`` returns the reviewed production adapter
(``walmart_gateway.WalmartCreationGateway``) only when the owner set ``WFS_CREATION_MODE``
to single / batch, the unified Walmart channel speaks the v3 signed protocol (the legacy
protocol only allows GET; creating and labels are POST) *and* the gateway can be built from
the server configuration; otherwise it returns ``DisabledGateway`` carrying the reason. There is no
local simulator on main (Rocky 2026-12-08); tests inject their own fake gateway.
"""

import logging
import os
from functools import lru_cache
from typing import Protocol

from app.core.api import ApiError
from app.modules.pmc_wfs.creation_config import MODE_REASONS, creation_mode

logger = logging.getLogger("szzsbj.pmc_wfs.gateway")


class CreationGateway(Protocol):
    enabled: bool
    reason: str | None

    def validate(self, snapshot: dict) -> None: ...
    def create(self, order_id: str, snapshot: dict, allocation: dict) -> list: ...
    def reconcile(self, order_id: str, snapshot: dict) -> list | None: ...
    def label(self, shipment_id: str, snapshot: dict, cartons: int | None = None) -> bytes: ...


class DisabledGateway:
    enabled = False

    def __init__(self, reason: str | None = None, code: str = "WFS_EXECUTION_DISABLED") -> None:
        self.reason = reason or MODE_REASONS["off"]
        self.code = code

    def validate(self, snapshot: dict) -> None:
        raise ApiError(
            code=self.code,
            status_code=503,
            message=f"{self.reason}；未创建货件，也未占用箱子",
            details={"reason": self.code},
        )


@lru_cache(maxsize=4)
def _production_gateway(mode: str):
    from app.db.session import get_session_factory
    from app.integrations.walmart.gateway import reviewed_store_id_map
    from app.modules.pmc_wfs.walmart_gateway import WalmartCreationGateway
    from app.modules.walmart_scf.persistence import build_production_gateway

    walmart = build_production_gateway(get_session_factory())
    return WalmartCreationGateway(walmart, mode=mode, store_map=reviewed_store_id_map())


CHANNEL_READ_ONLY_REASON = (
    "Walmart 通道还是只读协议（建货件、取箱唛要用 v3 签名写入），请联系管理员"
)


def channel_can_write() -> bool:
    """建货件、取箱唛都是 POST：旧版协议（1）在云函数里只许 GET，必须是 v3 签名契约。

    看的是服务器变量 ``SZZSBJ_WALMART_SCF_PROTOCOL``（默认 1），和统一 Walmart 通道选协议的
    口径一致（``app.integrations.walmart.gateway.ENV_PROTOCOL``）。"""
    from app.integrations.walmart.gateway import ENV_PROTOCOL

    return (os.getenv(ENV_PROTOCOL, "1").strip() or "1") == "3"


def get_creation_gateway() -> CreationGateway:
    mode = creation_mode()
    if mode == "off":
        return DisabledGateway()
    if not channel_can_write():
        # 开关开了但通道写不了：按钮置灰写原因，确认创建 503，不占箱子（生产预检 2026-12-11）
        return DisabledGateway(CHANNEL_READ_ONLY_REASON, code="WFS_CHANNEL_READ_ONLY")
    try:
        return _production_gateway(mode)
    except Exception as error:  # configuration problems surface as a reason, never a write
        code = getattr(error, "code", None) or type(error).__name__
        logger.warning("WFS creation gateway unavailable: %s", code)
        return DisabledGateway(f"Walmart 通道配置不可用（{code}），请联系管理员")
