"""Prepare an owner-reviewed per-store Token Broker plan; never deploy cloud resources."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

STORE = re.compile(r"^(?:HK|CN)[0-9]{4}$")
IDENTIFIER = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
REQUIRED = frozenset(
    {"execution_role", "secret_version", "private_proxy", "expected_egress_ipv4"}
)


class PlanRejected(ValueError):
    """Only non-sensitive diagnostic codes may leave this tool."""


def _private_endpoint(value: str) -> tuple[str, int]:
    try:
        url = urlsplit(value)
        address = ipaddress.IPv4Address(url.hostname or "")
        if (
            url.scheme != "http"
            or url.username is not None
            or url.password is not None
            or url.path
            or url.query
            or url.fragment
            or not url.port
            or not any(address in network for network in PRIVATE_NETWORKS)
        ):
            raise ValueError
        return str(address), url.port
    except (ValueError, TypeError):
        raise PlanRejected("PRIVATE_PROXY_REQUIRED") from None


def make_plan(config: object, selected: list[str]) -> dict:
    """Validate proposed isolation, not the actual network or effective CAM policy."""
    if not isinstance(config, dict) or not config:
        raise PlanRejected("STORE_CONFIG_REQUIRED")
    if (
        not selected
        or len(set(selected)) != len(selected)
        or any(not STORE.fullmatch(code) or code not in config for code in selected)
    ):
        raise PlanRejected("EXPLICIT_STORE_SELECTION_REQUIRED")
    roles = set()
    proxies = set()
    egress_ips = set()
    plans = {}
    # Check the complete supplied inventory, including stores not selected this time.
    for code, item in config.items():
        if not STORE.fullmatch(code) or not isinstance(item, dict) or set(item) != REQUIRED:
            raise PlanRejected("STORE_CONFIG_INVALID")
        if any(not isinstance(value, str) for value in item.values()):
            raise PlanRejected("STORE_CONFIG_INVALID")
        role = item["execution_role"]
        version = item["secret_version"]
        if not IDENTIFIER.fullmatch(role) or not IDENTIFIER.fullmatch(version):
            raise PlanRejected("ROLE_OR_VERSION_INVALID")
        proxy = _private_endpoint(item["private_proxy"])
        try:
            address = ipaddress.IPv4Address(item["expected_egress_ipv4"])
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise ValueError
        except ValueError:
            raise PlanRejected("PUBLIC_EGRESS_IP_REQUIRED") from None
        if role in roles or proxy in proxies or address in egress_ips:
            raise PlanRejected("STORE_ISOLATION_CONFLICT")
        roles.add(role)
        proxies.add(proxy)
        egress_ips.add(address)
        plans[code] = {
            "store": code,
            "function_name": f"szzsbj-walmart-{code.lower()}-token-broker",
            "region": "ap-guangzhou",
            "namespace": "default",
            "runtime": "Python3.10",
            "handler": "index.main_handler",
            "target_alias": "stable",
            "execution_role": role,
            "secret_name": f"walmart-{code}",
            "expected_egress_ipv4": str(address),
            "public_trigger": False,
            "function_url": False,
            "environment": {
                "SZZSBJ_WALMART_BOUND_STORE": code,
                "SZZSBJ_WALMART_SECRET_VERSION": version,
                "SZZSBJ_WALMART_TOKEN_BROKER_ENABLED": "0",
                "SZZSBJ_WALMART_PRIVATE_PROXIES": json.dumps(
                    {code: item["private_proxy"]}, separators=(",", ":")
                ),
            },
        }
    return {
        "kind": "review-only",
        "artifact": "walmart-token-broker-py310.zip",
        "network_and_cam_verified": False,
        "stores": [plans[code] for code in selected],
    }


def _no_duplicate_keys(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise PlanRejected("DUPLICATE_CONFIG_KEY")
        result[key] = value
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--stores", nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        plan = make_plan(
            json.loads(args.config.read_text(), object_pairs_hook=_no_duplicate_keys),
            args.stores,
        )
        # Do not overwrite an existing plan or follow an existing output symlink.
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(plan, stream, indent=2)
            stream.write("\n")
    except PlanRejected as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, ValueError, TypeError):
        raise SystemExit("PLAN_INPUT_OR_OUTPUT_INVALID") from None
    print("PLAN_CREATED=YES")
    print(f"STORE_COUNT={len(args.stores)}")
    print("CLOUD_CHANGED=NO")
    print("NETWORK_AND_CAM_VERIFIED=NO")


if __name__ == "__main__":
    main()
