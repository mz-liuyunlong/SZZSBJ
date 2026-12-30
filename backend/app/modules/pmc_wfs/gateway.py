"""Only the protected shared V3 composition may carry PMC operations."""

import os
from typing import Protocol

from app.core.api import ApiError


class CreationGateway(Protocol):
    enabled: bool
    reason: str | None

    def preview_destinations(self, snapshot: dict, order: dict, uid: str) -> dict: ...
    def validate(self, snapshot: dict) -> None: ...
    def cancel_order(self, order_id: str, snapshot: dict) -> object: ...
    def create(self, order_id: str, snapshot: dict, allocation: dict) -> list: ...
    def reconcile(self, order_id: str, snapshot: dict) -> list | None: ...
    def label(self, shipment_id: str, snapshot: dict, cartons: int | None = None) -> bytes: ...


class DisabledGateway:
    enabled = False

    def __init__(self, reason: str | None = None, code: str = "WFS_EXECUTION_DISABLED") -> None:
        self.reason = reason or "Walmart 公共网关暂不可用"
        self.code = code

    def validate(self, snapshot: dict) -> None:
        raise ApiError(
            code=self.code,
            status_code=503,
            message=f"{self.reason}；未创建货件，也未占用箱子",
            details={"reason": self.code},
        )

    def preview_destinations(self, snapshot, order, uid):
        raise ApiError(code="WFS_PREVIEW_UNAVAILABLE", status_code=503)

    def check(self, snapshot, action):
        self.validate(snapshot)


def get_creation_gateway() -> CreationGateway:
    from app.db.session import get_session_factory
    from app.integrations.walmart.gateway import public_execution_mode, reviewed_store_id_map
    from app.modules.pmc_wfs.walmart_gateway import WalmartCreationGateway
    from app.modules.walmart_scf.persistence import build_production_gateway

    try:
        if public_execution_mode(os.environ) == "legacy":
            raise ValueError
        factory = get_session_factory()
        walmart = build_production_gateway(factory)
        return WalmartCreationGateway(walmart, store_map=reviewed_store_id_map(), factory=factory)
    except Exception:
        return DisabledGateway("Walmart 公共网关暂不可用", "WFS_GATEWAY_UNAVAILABLE")
