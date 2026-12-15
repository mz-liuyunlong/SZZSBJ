"""Production composition for owner-selected V3 child routes; no automatic fallback."""

from __future__ import annotations

import os
from collections.abc import Mapping

from app.integrations.walmart.client import WalmartClient
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.gateway import (
    DEFAULT_SIGNING_KEY_FILE,
    ENV_CVM_ROLE,
    ENV_PROTOCOL,
    ENV_SIGNING_KEY_FILE,
    ENV_SIGNING_KEY_ID,
    ENV_TARGET_ROLE_ARN,
    FileOutbox,
    GatewayError,
    WalmartGateway,
    public_execution_mode,
    reviewed_store_id_map,
)
from app.integrations.walmart.owner_approval import approval_from_env
from app.integrations.walmart.request_budget import budget_from_env
from app.integrations.walmart.scan_recovery import RedisScanJournal
from app.integrations.walmart.scf_read_factory import RefreshingScfApi
from app.integrations.walmart.store_server.transport import parse_hosts
from app.integrations.walmart.store_server.v3_transport import V3StoreServerTransport
from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.walmart_scf.persistence import (
    DEFAULT_OUTBOX_DIR,
    OUTBOX_DIR_ENV,
    DbAuditSink,
    DbWriteLedger,
)

ENABLE_ENV = "SZZSBJ_WALMART_CHILD_V3_ENABLED"
HOSTS_ENV = "SZZSBJ_WALMART_CHILD_V3_HOSTS"


def child_route_selected(env: Mapping[str, str]) -> bool:
    """The installation/rollback lane never implicitly becomes a V3 lane."""
    if public_execution_mode(env) != "protected-shared":
        return False
    if env.get(ENABLE_ENV) != "1" or env.get(ENV_PROTOCOL, "").strip() != "3":
        raise GatewayError("WFS_STORE_SERVER_V3_REQUIRED")
    return True


def child_hosts(env: Mapping[str, str], stores: frozenset[str]) -> dict[str, str]:
    """Use independently installed forced-command aliases, not old shell aliases."""
    hosts = parse_hosts(env.get(HOSTS_ENV, ""))
    if not stores or not stores <= hosts.keys():
        raise GatewayError("WFS_STORE_SERVER_V3_REQUIRED")
    return {store: hosts[store] for store in sorted(stores)}


def build_child_gateway(
    *, stores: frozenset[str], operations: frozenset[str], env: Mapping[str, str] | None = None
) -> tuple[WalmartGateway, V3StoreServerTransport]:
    from app.db.session import get_session_factory

    env = os.environ if env is None else env
    if not child_route_selected(env):
        raise GatewayError("WFS_STORE_SERVER_V3_REQUIRED")
    if not stores <= frozenset(reviewed_store_id_map(env).values()):
        raise GatewayError("WALMART_STORE_NOT_AUTHORIZED")
    hosts = child_hosts(env, stores)
    role = env.get(ENV_CVM_ROLE, "").strip()
    arn = env.get(ENV_TARGET_ROLE_ARN, "").strip()
    kid = env.get(ENV_SIGNING_KEY_ID, "").strip()
    approval = approval_from_env(env)
    budget = budget_from_env(env)
    scan_journal = RedisScanJournal.from_env(env)
    if not role or not arn or not kid or approval is None:
        raise GatewayError("WALMART_SHARED_APPROVAL_REQUIRED")
    if budget is None or scan_journal is None:
        raise GatewayError("WALMART_SHARED_FOUNDATION_REQUIRED")
    registry = reviewed_registry()
    signer = ContractSigner.from_pem_file(
        env.get(ENV_SIGNING_KEY_FILE, DEFAULT_SIGNING_KEY_FILE).strip(),
        kid=kid,
        registry=registry,
    )
    cloud = RefreshingScfApi(CachedScfAssumeRoleIdentity(cvm_role=role, target_role_arn=arn))
    transport = V3StoreServerTransport(
        hosts=hosts,
        cloud_api=cloud,
        signer=signer,
        owner_approval=approval,
        operations=operations,
        enabled=lambda: (
            child_route_selected(os.environ) and child_hosts(os.environ, stores) == hosts
        ),
    )
    client = WalmartClient(
        registry, allowed_stores=stores, configured_stores=stores, gateway=transport
    )
    factory = get_session_factory()
    outbox = FileOutbox(env.get(OUTBOX_DIR_ENV, "").strip() or DEFAULT_OUTBOX_DIR)
    return (
        WalmartGateway(
            client,
            audit=DbAuditSink(factory),
            ledger=DbWriteLedger(factory),
            outbox=outbox,
            budget=budget,
            scan_journal=scan_journal,
            protected_non_get=True,
        ),
        transport,
    )
