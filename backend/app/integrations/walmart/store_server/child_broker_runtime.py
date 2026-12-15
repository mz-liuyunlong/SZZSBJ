"""Owner-managed SCF entrypoint: authorize V3, return only an opaque child grant."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from cryptography.fernet import Fernet

from app.integrations.walmart.cloud_safety import CloudSafetyGate, security_mode
from app.integrations.walmart.contracts import ContractError
from app.integrations.walmart.https_transport import _private_proxy
from app.integrations.walmart.scf_runtime import (
    CONTRACT_POLICY_SOURCE_ENV,
    LIVE_MODE_READ_ONLY,
    LIVE_MODE_READ_WRITE,
    _function_name_from_env,
    _max_risk_from_env,
    _verifier_from_env,
)
from app.integrations.walmart.store_server.v3_admission import ChildGrantBroker
from app.integrations.walmart.tencent_api import TemporaryTencentIdentity, TencentApiClient
from app.integrations.walmart.tencent_ssm import TencentSsmResolver
from app.integrations.walmart.token_broker import issue_store_token

ENABLE_ENV = "SZZSBJ_WALMART_CHILD_GRANT_ENABLED"
KEY_ENV = "SZZSBJ_WALMART_CHILD_GRANT_KEY"


def _build(store: str) -> ChildGrantBroker:
    env = os.environ
    mode = env.get("SZZSBJ_WALMART_LIVE_MODE")
    if (
        not re.fullmatch(r"(?:HK|CN)[0-9]{4}", store)
        or _function_name_from_env() != f"szzsbj-walmart-{store.lower()}-token-broker"
        or security_mode(env) != "protected-contracts"
        or env.get(CONTRACT_POLICY_SOURCE_ENV) != "shared"
        or env.get("SZZSBJ_WALMART_TOKEN_BROKER_ENABLED") == "1"
        or mode not in (LIVE_MODE_READ_ONLY, LIVE_MODE_READ_WRITE)
        or any(
            env.get(name, "").strip()
            for name in (
                "SZZSBJ_WALMART_APPROVED_READ_KEYS",
                "SZZSBJ_WALMART_APPROVED_WRITE_KEYS",
                "SZZSBJ_WALMART_CONTRACT_FILE",
                "SZZSBJ_WALMART_CONTRACT_SHA256",
            )
        )
    ):
        raise ContractError("WALMART_CHILD_BROKER_CONFIG_INVALID")
    verifier = _verifier_from_env(store)
    if verifier is None or not verifier.shared_replay:
        raise ContractError("WALMART_SHARED_REPLAY_REQUIRED")
    cipher = Fernet(env[KEY_ENV].encode("ascii"))
    routes = json.loads(env.get("SZZSBJ_WALMART_PRIVATE_PROXIES", "{}"))
    if not isinstance(routes, dict) or set(routes) != {store}:
        raise ContractError("WALMART_CHILD_BROKER_CONFIG_INVALID")
    proxy = _private_proxy(routes[store])

    def token_provider(requested_store: str) -> tuple[str, int]:
        if requested_store != store:
            raise ContractError("WALMART_CHILD_BROKER_CONFIG_INVALID")
        resolver = TencentSsmResolver(
            TencentApiClient(TemporaryTencentIdentity.from_environment()),
            approved_stores=frozenset({store}),
            version=env.get("SZZSBJ_WALMART_SECRET_VERSION", "v1"),
        )
        # This internal helper is not a published handler. Its plaintext result
        # remains inside this trusted process, where the grant is encrypted.
        result = issue_store_token(
            {"version": 1, "operation": "issue_store_token", "store_code": store},
            bound_store=store,
            secret_resolver=resolver,
            proxy=proxy,
        )
        return result["access_token"], result["expires_in"]

    return ChildGrantBroker(
        store=store,
        verifier=verifier,
        gate=CloudSafetyGate.from_env(env),
        cipher=cipher,
        token_provider=token_provider,
        max_risk=_max_risk_from_env(mode == LIVE_MODE_READ_WRITE),
    )


def main_handler(event: object, context: object) -> dict[str, Any]:
    del context
    if os.environ.get(ENABLE_ENV) != "1":
        return {"success": False, "status": "WALMART_CHILD_BROKER_DISABLED"}
    store = os.environ.get("SZZSBJ_WALMART_BOUND_STORE", "")
    if not isinstance(event, dict) or event.get("store_code") != store:
        return {"success": False, "status": "WALMART_CHILD_ADMISSION_DENIED"}
    health = event == {"operation": "health", "store_code": store}
    if not health and (
        type(event.get("version")) is not int
        or event.get("version") != 3
        or event.get("operation") != "marketplace_call"
    ):
        return {"success": False, "status": "WALMART_CHILD_ADMISSION_DENIED"}
    try:
        broker = _build(store)
        if health:
            # Configuration check only; no token issued and no provider request.
            return {"success": True, "status": "CHILD_BROKER_CONFIGURED", "store_code": store}
        return broker.invoke(event)
    except Exception:
        return {"success": False, "status": "WALMART_CHILD_BROKER_UNAVAILABLE"}
