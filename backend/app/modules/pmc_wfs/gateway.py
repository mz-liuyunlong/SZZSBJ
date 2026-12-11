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


# 店铺子服务器线路（C2c，刘云龙 2026-12-11）：
# 主服务器 → 云函数取短期 Token → SSH → 子服务器请求 Walmart
ROUTE_ENV = "SZZSBJ_WALMART_WFS_ROUTE"  # "store-server" 打开这条线路
# {"HK2612": "wmt-hk2612"}：开通的店铺 → 主服务器已有的 SSH 别名
HOSTS_ENV = "SZZSBJ_WALMART_WFS_STORE_HOSTS"
STORE_SERVER_ROUTE = "store-server"

CHANNEL_READ_ONLY_REASON = (
    "Walmart 通道还是只读协议，建货件的店铺子服务器线路也没配置，请联系管理员"
)


def store_server_route() -> bool:
    return os.getenv(ROUTE_ENV, "").strip() == STORE_SERVER_ROUTE


def channel_can_write() -> bool:
    """建货件、取箱唛都是 POST。能写的只有两种线路：店铺子服务器线路（``ROUTE_ENV``），
    或统一 Walmart 通道的 v3 签名契约（``SZZSBJ_WALMART_SCF_PROTOCOL=3``）；
    旧版协议 1 在云函数里只许 GET。"""
    from app.integrations.walmart.gateway import ENV_PROTOCOL

    return store_server_route() or (os.getenv(ENV_PROTOCOL, "1").strip() or "1") == "3"


@lru_cache(maxsize=4)
def _store_server_gateway(mode: str, hosts_raw: str):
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
    from app.integrations.walmart.store_server_transport import StoreServerTransport, parse_hosts
    from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
    from app.integrations.walmart.token_client import store_token_invoker
    from app.integrations.walmart.unified_api import reviewed_registry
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
    role = os.getenv(ENV_CVM_ROLE, "").strip()
    arn = os.getenv(ENV_TARGET_ROLE_ARN, "").strip()
    if not role or not arn:
        raise GatewayError("WALMART_GATEWAY_CONFIG_INVALID")
    stores = frozenset(hosts)
    cloud = RefreshingScfApi(CachedScfAssumeRoleIdentity(cvm_role=role, target_role_arn=arn))

    def token(store: str):
        return store_token_invoker(cloud_api=cloud, store_code=store, authorized_stores=stores)

    client = WalmartClient(
        reviewed_registry(),
        allowed_stores=stores,
        configured_stores=stores,
        gateway=StoreServerTransport(hosts=hosts, token_provider=token),
    )
    factory = get_session_factory()
    outbox = FileOutbox(os.environ.get(OUTBOX_DIR_ENV, "").strip() or DEFAULT_OUTBOX_DIR)
    walmart = WalmartGateway(
        client, audit=DbAuditSink(factory), ledger=DbWriteLedger(factory), outbox=outbox
    )
    return WalmartCreationGateway(
        walmart, mode=mode, store_map=reviewed_store_id_map(), stores=stores
    )


def get_creation_gateway() -> CreationGateway:
    mode = creation_mode()
    if mode == "off":
        return DisabledGateway()
    if not channel_can_write():
        # 开关开了但通道写不了：按钮置灰写原因，确认创建 503，不占箱子（生产预检 2026-12-11）
        return DisabledGateway(CHANNEL_READ_ONLY_REASON, code="WFS_CHANNEL_READ_ONLY")
    try:
        if store_server_route():
            return _store_server_gateway(mode, os.getenv(HOSTS_ENV, ""))
        return _production_gateway(mode)
    except Exception as error:  # configuration problems surface as a reason, never a write
        code = getattr(error, "code", None) or type(error).__name__
        logger.warning("WFS creation gateway unavailable: %s", code)
        return DisabledGateway(f"Walmart 通道配置不可用（{code}），请联系管理员")
