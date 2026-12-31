"""Shared with the offline Windows pilot. Keep this module standard-library only."""

import json
import os
import re
from pathlib import Path
from typing import Any


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key")
    return result


def load_accounts() -> tuple[dict[str, str], str]:
    path = os.environ.get("SZZSBJ_ADS_BILLING_ACCOUNTS_FILE")
    try:
        source = (
            Path(path) if path is not None else Path(__file__).with_name("billing_accounts.json")
        )
        config = json.loads(source.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
        if not isinstance(config, dict) or set(config) != {"pilot", "accounts"}:
            raise ValueError
        accounts, pilot = config["accounts"], config["pilot"]
        if (
            not isinstance(accounts, dict)
            or not isinstance(pilot, str)
            or pilot not in accounts
            or "CN2502" in accounts
            or any(
                not re.fullmatch(r"(?:CN|HK)[0-9]{4}", code)
                or not isinstance(adv, str)
                or not re.fullmatch(r"[0-9]{1,32}", adv)
                for code, adv in accounts.items()
            )
            or len(set(accounts.values())) != len(accounts)
        ):
            raise ValueError
        return accounts, pilot
    except (OSError, ValueError, TypeError):
        raise ValueError("ADS_BILLING_CONFIG_INVALID") from None


ADVERTISERS, STORE = load_accounts()
ADVERTISER = ADVERTISERS[STORE]
REF = f"pilot:{STORE}"
