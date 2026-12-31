"""An owner-published active cohort, read once per client construction."""

import json
import os
import stat
from collections.abc import Mapping

from app.integrations.walmart.planner import valid_store

SNAPSHOT = "SZZSBJ_WALMART_ACTIVE_SNAPSHOT"
MAPPING = "SZZSBJ_WALMART_SCF_STORE_ID_MAP"
APPROVED = "SZZSBJ_WALMART_AUTO_APPROVAL_STORES"


def read_snapshot(path):
    return _read_owned_snapshot(path, 0)


def _read_owned_snapshot(path, uid):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != uid
                or info.st_mode & 0o022
                or info.st_size > 131072
            ):
                raise ValueError
            data = json.load(handle)
        source = data["source_account_ref"]
        if not isinstance(source, str) or not 1 <= len(source) <= 128 or source.strip() != source:
            raise ValueError
        mapping = data["mapping"]
        approved = data["active"]
        if (
            not isinstance(mapping, dict)
            or any(
                not isinstance(k, str) or not k or not valid_store(v) for k, v in mapping.items()
            )
            or not isinstance(approved, list)
            or not 1 <= len(approved) <= 200
            or len(set(approved)) != len(approved)
            or any(not valid_store(code) for code in approved)
            or not set(approved) <= set(mapping.values())
            or len(mapping) != len(set(mapping.values()))
        ):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError, KeyError):
        from app.integrations.walmart.gateway import GatewayError

        raise GatewayError("WALMART_COHORT_INVALID") from None


def reviewed_source():
    """Only the trusted snapshot binds the source. Static installations retain their scope."""
    path = os.environ.get(SNAPSHOT)
    return read_snapshot(path)["source_account_ref"] if path else None


def runtime_env(env: Mapping[str, str]) -> Mapping[str, str]:
    path = env.get(SNAPSHOT)
    if not path:
        return env
    data = read_snapshot(path)
    result = dict(env)
    result.pop(SNAPSHOT)
    result.update({MAPPING: json.dumps(data["mapping"]), APPROVED: ",".join(data["active"])})
    return result


def owner_scope(baseline, path):
    if not path:
        return baseline
    from app.integrations.walmart.auto_approval import load_rules
    from app.integrations.walmart.contracts import sha256_hex

    state = read_snapshot(path)
    raw = state["rules"]
    rules = load_rules(raw, reviewed_digest=sha256_hex(raw))
    if (
        set(rules) != set(state["active"])
        or not baseline.items() <= rules.items()
        or not all(r.delegated for r in rules.values())
    ):
        raise ValueError("WALMART_COHORT_INVALID")
    return rules
