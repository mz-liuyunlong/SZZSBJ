"""财务 WFS 仅使用公共网关。旧白名单仅用于提示未迁移配置。"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from functools import lru_cache
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.walmart.gateway import Actor, GatewayError, reviewed_store_id_map
from app.modules.finance_walmart.routing import gateway_stores, uses_gateway
from app.modules.wfs_fees.report_sync.walmart import REPORT_OPERATIONS

GATEWAY_ACTOR = "walmart-finance-wfs"

STORES_ENV: Final = "FINANCE_WFS_REPORT_STORES"
PAUSED: Final = "WFS_REPORT_PAUSED"
_STORE: Final = re.compile(r"^(?:HK|CN)[0-9]{4}$")


def allowed_store_codes(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """财务白名单（店铺代码，逗号分隔）；不合规的项忽略。没设 = 空。"""
    env = os.environ if env is None else env
    parts = (part.strip().upper() for part in env.get(STORES_ENV, "").split(","))
    return frozenset(part for part in parts if _STORE.fullmatch(part))


def routed_gateway(code: str) -> bool:
    return uses_gateway(gateway_stores("WFS"), code)


def eligible_stores(env: Mapping[str, str] | None = None) -> dict[str, str]:
    return runnable_stores(env)[0]


def runnable_stores(env: Mapping[str, str] | None = None) -> tuple[dict[str, str], str | None]:
    env = os.environ if env is None else env
    try:
        migrated = gateway_stores("WFS", env)
    except GatewayError as error:
        return {}, error.code
    if not migrated:
        return {}, "WFS_REPORT_GATEWAY_REQUIRED" if allowed_store_codes(
            env
        ) else "WFS_REPORT_ALLOWLIST_EMPTY"
    try:
        mapping = reviewed_store_id_map(env)
    except GatewayError:
        return {}, "WFS_REPORT_MAPPING_MISSING"

    if not mapping:
        return {}, "WFS_REPORT_MAPPING_MISSING"
    # Automatic authorization can cover fewer stores than the shared ID map.
    approved = set(mapping.values())
    if env.get("SZZSBJ_WALMART_GATEWAY_AUTHORIZATION") == "all-authorized-v3":
        approved.intersection_update(env.get("SZZSBJ_WALMART_AUTO_APPROVAL_STORES", "").split(","))
    stores = {
        key: code
        for key, code in mapping.items()
        if code in approved and uses_gateway(migrated, code)
    }
    return stores, None if stores else "WFS_REPORT_GATEWAY_REQUIRED"


def task_enabled(session: Session) -> bool:
    """任务中心这条同步：接口可用且有一条配置是启用的。"""
    from app.modules.integration_sync.models import IntegrationInterface, IntegrationSyncConfig
    from app.modules.integration_sync.walmart_wfs_fee_catalog import (
        WALMART_WFS_FEE_PROVIDER,
        WALMART_WFS_FEE_SYNC_SPEC,
    )

    row = session.execute(
        select(IntegrationSyncConfig.id)
        .join(IntegrationInterface, IntegrationInterface.id == IntegrationSyncConfig.interface_id)
        .where(
            IntegrationInterface.provider == WALMART_WFS_FEE_PROVIDER,
            IntegrationInterface.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key,
            IntegrationInterface.outbound_enabled.is_(True),
            IntegrationSyncConfig.is_enabled.is_(True),
        )
        .limit(1)
    ).first()
    return row is not None


def gate(
    session: Session, store_code: str, store_id: str, env: Mapping[str, str] | None = None
) -> str | None:
    """每个出站步骤前重新验证选店与任务开关。"""
    stores, diagnostic = runnable_stores(env)
    if stores.get(store_id) != store_code:
        return diagnostic if diagnostic == "WALMART_FINANCE_ROUTE_INVALID" else PAUSED
    if not task_enabled(session):
        return PAUSED
    return None


def production_call() -> Callable[..., Any]:
    """Build the V3 gateway lazily for a selected store."""
    from app.db.session import get_session_factory
    from app.modules.walmart_scf.persistence import build_production_gateway

    @lru_cache(maxsize=1)
    def shared():
        return build_production_gateway(get_session_factory())

    def call(store_code: str, operation_key: str, *, params=None, body=None, submission_ref=None):
        if operation_key not in REPORT_OPERATIONS or not routed_gateway(store_code):
            raise GatewayError("WALMART_FINANCE_ROUTE_INVALID")
        extra = {}
        if operation_key == "report_request_create":
            if not submission_ref:
                raise GatewayError("WALMART_IDEMPOTENCY_KEY_REQUIRED")
            extra = {"approval_ref": submission_ref, "idempotency_key": submission_ref}
        actor = Actor.system(
            GATEWAY_ACTOR, operations=REPORT_OPERATIONS, store_codes=frozenset({store_code})
        )
        return shared().call(
            store_code, operation_key, actor=actor, params=params, body=body, **extra
        )

    return call
