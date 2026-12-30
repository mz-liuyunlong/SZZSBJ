"""Single authorized GET inside the API container. No control-plane credentials."""

import json
import os
import sys

from app.integrations.walmart.cohort import MAPPING
from app.integrations.walmart.planner import valid_store
from app.integrations.walmart.tencent_scf import probe_identity


def probe(code):
    from app.db.session import get_session_factory
    from app.integrations.walmart.gateway import Actor
    from app.modules.walmart_scf.persistence import build_production_gateway

    if not valid_store(code) or not os.getenv("SZZSBJ_WALMART_PROBE_VERSION"):
        raise ValueError
    probe_identity.set(None)
    gateway = build_production_gateway(get_session_factory())
    result = gateway.call(
        code,
        "wfs_inventory",
        actor=Actor.system("enrollment", operations=["wfs_inventory"], store_codes=[code]),
        params={"limit": 1},
    )
    if result.status_code != 200 or not result.ok or gateway.pending_audit:
        raise ValueError
    validate_inventory(result.data, code)


def validate_inventory(data, code):
    expected = os.environ.get("SZZSBJ_WALMART_PROBE_CLIENT_SHA256")
    if not expected or probe_identity.get() != (code, expected):
        raise ValueError
    probe_identity.set(None)
    mapping = json.loads(os.environ[MAPPING])
    if len(mapping) != 1 or list(mapping.values()) != [code] or not isinstance(data, dict):
        raise ValueError
    number = next(iter(mapping))
    payload = data.get("payload", data.get("elements"))
    if not isinstance(payload, dict) or data.get("verification_required") or data.get("errors"):
        raise ValueError
    rows = payload.get("inventory")
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError
    for row in [data, payload, *rows]:
        if (
            not isinstance(row, dict)
            or ("storeCode" in row and row["storeCode"] != code)
            or ("storeId" in row and str(row["storeId"]) != number)
        ):
            raise ValueError


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError
        probe(sys.argv[1])
    except Exception:
        sys.exit("WALMART_PROBE_FAILED")
