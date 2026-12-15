"""Explicit external-operation port. No mock or write-enabled fallback in application code.

``get_creation_gateway`` returns the reviewed production adapter
(``walmart_gateway.WalmartCreationGateway``) only when the owner set ``WFS_CREATION_MODE``
to single / batch *and* the store-server route is on (``ROUTE_ENV``) and can be built from the
server configuration; otherwise it returns ``DisabledGateway`` carrying the reason.

建货件只走店铺子服务器这一条线路（刘云龙 2026-12-11，#424 终审）：线路关了就停止建货件，
不会自动换成云函数直接请求 Walmart（统一通道的协议变量不影响这里）。There is no local
simulator on main (Rocky 2026-12-08); tests inject their own fake gateway.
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


# 店铺子服务器线路（C2c，刘云龙 2026-12-11）：
# 主服务器 → 云函数取短期 Token → SSH → 子服务器请求 Walmart
ROUTE_ENV = "SZZSBJ_WALMART_WFS_ROUTE"  # "store-server" 打开这条线路
# {"HK2612": "wmt-hk2612"}：开通的店铺 → 主服务器已有的 SSH 别名
HOSTS_ENV = "SZZSBJ_WALMART_WFS_STORE_HOSTS"
STORE_SERVER_ROUTE = "store-server"

ROUTE_OFF_CODE = "WFS_STORE_SERVER_ROUTE_OFF"
ROUTE_OFF_REASON = "建货件只走店铺子服务器线路，这条线路没有打开，已停止建货件，请联系管理员"


def store_server_route() -> bool:
    return os.getenv(ROUTE_ENV, "").strip() == STORE_SERVER_ROUTE


def _strict_route_blocked() -> bool:
    from app.integrations.walmart.gateway import GatewayError
    from app.modules.walmart_scf.child_gateway import child_route_selected

    try:
        child_route_selected(os.environ)
    except GatewayError:
        return True
    return False


def channel_can_write() -> bool:
    """保留店铺子服务器线路；严格 V3 模式禁止未验收的旧执行器。"""
    return store_server_route() and not _strict_route_blocked()


@lru_cache(maxsize=4)
def _store_server_gateway(mode: str, hosts_raw: str, protected: bool = False):
    """Store-server route: the same WalmartGateway (authorisation, write ledger, audit) over
    ``StoreServerTransport`` instead of the cloud executor."""
    from app.db.session import get_session_factory
    from app.integrations.walmart.client import WalmartClient
    from app.integrations.walmart.gateway import (
        ENV_CVM_ROLE,
        ENV_TARGET_ROLE_ARN,
        FileOutbox,
        GatewayError,
        WalmartGateway,
        reviewed_store_id_map,
    )
    from app.integrations.walmart.scf_read_factory import RefreshingScfApi
    from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
    from app.integrations.walmart.token_client import store_token_invoker
    from app.integrations.walmart.unified_api import reviewed_registry
    from app.modules.pmc_wfs.store_server import OPERATIONS, StoreServerTransport, parse_hosts
    from app.modules.pmc_wfs.walmart_gateway import WalmartCreationGateway
    from app.modules.walmart_scf.persistence import (
        DEFAULT_OUTBOX_DIR,
        OUTBOX_DIR_ENV,
        DbAuditSink,
        DbWriteLedger,
    )

    hosts = parse_hosts(hosts_raw)
    if not hosts:
        raise GatewayError("WFS_STORE_HOSTS_INVALID")
    from app.modules.walmart_scf.child_gateway import build_child_gateway, child_route_selected

    if child_route_selected(os.environ) != protected:
        raise GatewayError("WFS_STORE_SERVER_V3_REQUIRED")
    if protected:
        walmart, transport = build_child_gateway(
            stores=frozenset(hosts), operations=OPERATIONS
        )
        return WalmartCreationGateway(
            walmart,
            mode=mode,
            store_map=reviewed_store_id_map(),
            stores=frozenset(hosts),
            readiness=transport.readiness,
            protected=True,
        )
    role = os.getenv(ENV_CVM_ROLE, "").strip()
    arn = os.getenv(ENV_TARGET_ROLE_ARN, "").strip()
    if not role or not arn:
        raise GatewayError("WALMART_GATEWAY_CONFIG_INVALID")
    stores = frozenset(hosts)
    cloud = RefreshingScfApi(CachedScfAssumeRoleIdentity(cvm_role=role, target_role_arn=arn))

    def token(store: str):
        return store_token_invoker(cloud_api=cloud, store_code=store, authorized_stores=stores)

    # 公共层要求显式声明操作（C3）：PMC 只走建货件的 3 个
    transport = StoreServerTransport(hosts=hosts, token_provider=token, operations=OPERATIONS)
    client = WalmartClient(
        reviewed_registry(),
        allowed_stores=stores,
        configured_stores=stores,
        gateway=transport,
    )
    factory = get_session_factory()
    outbox = FileOutbox(os.environ.get(OUTBOX_DIR_ENV, "").strip() or DEFAULT_OUTBOX_DIR)
    walmart = WalmartGateway(
        client, audit=DbAuditSink(factory), ledger=DbWriteLedger(factory), outbox=outbox
    )
    return WalmartCreationGateway(
        walmart,
        mode=mode,
        store_map=reviewed_store_id_map(),
        stores=stores,
        readiness=transport.readiness,
    )


def get_creation_gateway() -> CreationGateway:
    mode = creation_mode()
    if mode == "off":
        return DisabledGateway()
    if _strict_route_blocked():
        return DisabledGateway(
            "子服务器 V3 安全执行层尚未验收，请勿提前切换严格模式",
            code="WFS_STORE_SERVER_V3_REQUIRED",
        )
    if not channel_can_write():
        # 开关开了但子服务器线路没开（或已关闭）：停止建货件，按钮置灰写原因，
        # 确认创建 503，不占箱子；不换别的线路（#424 终审）
        return DisabledGateway(ROUTE_OFF_REASON, code=ROUTE_OFF_CODE)
    try:
        from app.modules.walmart_scf.child_gateway import child_route_selected

        return _store_server_gateway(
            mode, os.getenv(HOSTS_ENV, ""), child_route_selected(os.environ)
        )
    except Exception as error:  # configuration problems surface as a reason, never a write
        code = getattr(error, "code", None) or type(error).__name__
        logger.warning("WFS creation gateway unavailable: %s", code)
        return DisabledGateway(f"Walmart 通道配置不可用（{code}），请联系管理员")
