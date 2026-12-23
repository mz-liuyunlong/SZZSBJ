"""财务 WFS 按店分流。迁移店只经受保护公共网关，其余店保留原线路。"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from functools import lru_cache
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.walmart.gateway import Actor, GatewayError, reviewed_store_id_map
from app.integrations.walmart.store_server.transport import REPORT_OPERATIONS
from app.modules.finance_walmart.routing import gateway_stores, uses_gateway

GATEWAY_ACTOR = "walmart-finance-wfs"

STORES_ENV: Final = "FINANCE_WFS_REPORT_STORES"
# 子服务器别名表：和 PMC 建货件共用（{"HK2612": "wmt-hk2612"}）
HOSTS_ENV: Final = "SZZSBJ_WALMART_WFS_STORE_HOSTS"
ACTOR_UID: Final = "finance-wfs-fee-report-sync"
SSH_TIMEOUTS: Final = {
    "report_requests_list": 50,
    "report_request_create": 50,
    "report_request_status_get": 50,
    "report_download": 110,
    "review_accelerator_items": 50,
}
PAUSED: Final = "WFS_REPORT_PAUSED"
_STORE: Final = re.compile(r"^(?:HK|CN)[0-9]{4}$")


def allowed_store_codes(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """财务白名单（店铺代码，逗号分隔）；不合规的项忽略。没设 = 空。"""
    env = os.environ if env is None else env
    parts = (part.strip().upper() for part in env.get(STORES_ENV, "").split(","))
    return frozenset(part for part in parts if _STORE.fullmatch(part))


def routed_hosts(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """子服务器别名表；配错按「没有子服务器」处理（不跑，也不回落）。"""
    from app.integrations.walmart.store_server.transport import StoreServerUnavailable, parse_hosts

    env = os.environ if env is None else env
    try:
        return parse_hosts(env.get(HOSTS_ENV, ""))
    except StoreServerUnavailable:
        return {}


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
    allowed = allowed_store_codes(env)
    legacy = allowed.intersection(routed_hosts(env))
    if not migrated and not legacy:
        return {}, "WFS_REPORT_HOSTS_MISSING" if allowed else "WFS_REPORT_ALLOWLIST_EMPTY"
    try:
        mapping = reviewed_store_id_map(env)
    except GatewayError:
        return {}, "WFS_REPORT_MAPPING_MISSING"

    # Automatic authorization can cover fewer stores than the shared ID map.
    approved = set(mapping.values())
    if env.get("SZZSBJ_WALMART_GATEWAY_AUTHORIZATION") == "all-authorized-v3":
        approved.intersection_update(env.get("SZZSBJ_WALMART_AUTO_APPROVAL_STORES", "").split(","))
    stores = {
        key: code
        for key, code in mapping.items()
        if (code in approved if uses_gateway(migrated, code) else code in legacy)
    }
    return stores, None if stores else "WFS_REPORT_MAPPING_MISSING"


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


def gate(session: Session, store_code: str, env: Mapping[str, str] | None = None) -> str | None:
    """每个出站步骤前重新验证选店与任务开关。"""
    stores, diagnostic = runnable_stores(env)
    if store_code not in stores.values():
        return diagnostic if diagnostic == "WALMART_FINANCE_ROUTE_INVALID" else PAUSED
    if not task_enabled(session):
        return PAUSED
    return None


@lru_cache(maxsize=4)
def _gateway(hosts_raw: str, stores_raw: str):
    from app.db.session import get_session_factory
    from app.integrations.walmart.client import WalmartClient
    from app.integrations.walmart.gateway import (
        ENV_CVM_ROLE,
        ENV_TARGET_ROLE_ARN,
        Actor,
        FileOutbox,
        GatewayError,
        WalmartGateway,
    )
    from app.integrations.walmart.scf_read_factory import RefreshingScfApi
    from app.integrations.walmart.store_server.transport import StoreServerTransport
    from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
    from app.integrations.walmart.token_client import store_token_invoker
    from app.integrations.walmart.unified_api import reviewed_registry
    from app.modules.walmart_scf.persistence import (
        DEFAULT_OUTBOX_DIR,
        OUTBOX_DIR_ENV,
        DbAuditSink,
    )

    env = {HOSTS_ENV: hosts_raw, STORES_ENV: stores_raw}
    allowed = allowed_store_codes(env)
    hosts = {code: alias for code, alias in routed_hosts(env).items() if code in allowed}
    if not hosts:
        raise GatewayError("WFS_STORE_SERVER_NOT_ROUTED")
    role = os.getenv(ENV_CVM_ROLE, "").strip()
    arn = os.getenv(ENV_TARGET_ROLE_ARN, "").strip()
    if not role or not arn:
        raise GatewayError("WALMART_GATEWAY_CONFIG_INVALID")
    stores = frozenset(hosts)
    cloud = RefreshingScfApi(CachedScfAssumeRoleIdentity(cvm_role=role, target_role_arn=arn))

    def token(store: str):
        return store_token_invoker(cloud_api=cloud, store_code=store, authorized_stores=stores)

    transport = StoreServerTransport(
        hosts=hosts,
        token_provider=token,
        operations=REPORT_OPERATIONS,
        op_timeouts=SSH_TIMEOUTS,
    )
    client = WalmartClient(
        reviewed_registry(), allowed_stores=stores, configured_stores=stores, gateway=transport
    )
    outbox = FileOutbox(os.environ.get(OUTBOX_DIR_ENV, "").strip() or DEFAULT_OUTBOX_DIR)
    walmart = WalmartGateway(client, audit=DbAuditSink(get_session_factory()), outbox=outbox)
    actor = Actor.system(ACTOR_UID, operations=REPORT_OPERATIONS, store_codes=stores)
    return walmart, actor


def production_call() -> Callable[..., Any]:
    """Build the public gateway only for a selected store, never on legacy fallback."""
    from app.db.session import get_session_factory
    from app.modules.walmart_scf.persistence import build_production_gateway

    @lru_cache(maxsize=1)
    def shared():
        return build_production_gateway(get_session_factory())

    def call(store_code: str, operation_key: str, *, params=None, body=None, submission_ref=None):
        if routed_gateway(store_code):
            walmart = shared()
            actor = Actor.system(
                GATEWAY_ACTOR, operations=REPORT_OPERATIONS, store_codes=walmart.stores
            )
            extra = {}
            if operation_key == "report_request_create":
                if not submission_ref:
                    raise GatewayError("WALMART_IDEMPOTENCY_KEY_REQUIRED")
                extra = {"approval_ref": submission_ref, "idempotency_key": submission_ref}
            return walmart.call(
                store_code, operation_key, actor=actor, params=params, body=body, **extra
            )
        if submission_ref:
            raise GatewayError("WALMART_FINANCE_ROUTE_INVALID")
        walmart, actor = _gateway(os.getenv(HOSTS_ENV, ""), os.getenv(STORES_ENV, ""))
        return walmart.call(store_code, operation_key, actor=actor, params=params, body=body)

    return call
