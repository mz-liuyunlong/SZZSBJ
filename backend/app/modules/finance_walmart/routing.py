"""Finance rollout selection. Authorization remains with the production gateway."""

import os
import re
from collections.abc import Mapping
from typing import Literal

from app.integrations.walmart.gateway import GatewayError, public_execution_mode


def gateway_stores(
    line: Literal["SEM", "RECON", "WFS"], env: Mapping[str, str] | None = None
) -> frozenset[str]:
    env = os.environ if env is None else env
    mode = public_execution_mode(env)
    if mode == "protected-shared":
        return frozenset({"*"})
    raw = env.get(f"SZZSBJ_FINANCE_WALMART_GATEWAY_{line}", "").strip()
    if not raw:
        return frozenset()
    stores = frozenset(part.strip().upper() for part in raw.split(","))
    if mode == "legacy" or (
        raw != "*" and not all(re.fullmatch(r"(?:CN|HK)[0-9]{4}", code) for code in stores)
    ):
        raise GatewayError("WALMART_FINANCE_ROUTE_INVALID")
    return stores


def uses_gateway(stores: frozenset[str], code: str) -> bool:
    return "*" in stores or code in stores
