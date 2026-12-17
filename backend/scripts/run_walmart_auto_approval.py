"""Run only on the independent approval host. Never signs or invokes SCF."""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

from app.integrations.walmart.auto_approval import (
    RELAY_ENV,
    OwnerWorker,
    load_rules,
    mailbox_client,
)
from app.integrations.walmart.contract_signing import ContractVerifier
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.owner_approval import _directory, read_private_json
from app.integrations.walmart.unified_api import reviewed_registry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--reviewed-digest")
    args = parser.parse_args()
    try:
        # Refuse accidental deployment inside the main server or SCF environment.
        if any(
            k in os.environ
            for k in (
                RELAY_ENV,
                "SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_FILE",
                "SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_ID",
                "SZZSBJ_WALMART_BOUND_STORE",
                "SZZSBJ_WALMART_OWNER_APPROVAL_DIR",
            )
        ):
            raise ValueError
        directory = _directory(args.rules.parent)
        try:
            raw = read_private_json(directory, args.rules.name, limit=262144)
        finally:
            os.close(directory)
        digest = sha256_hex(raw)
        rules = load_rules(raw, reviewed_digest=digest if args.check else args.reviewed_digest)
        if args.check:
            print("RULES_SHA256=" + digest)
            return 0
        public = os.environ["SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS"]
        for store, rule in rules.items():
            verifier = ContractVerifier.from_env_json(
                public, bound_store=store, bound_function=f"szzsbj-walmart-{store.lower()}-executor"
            )
            if rule.kid not in verifier._keys:
                raise ValueError
        worker = OwnerWorker(rules, reviewed_registry(), public)
        # Separate ACL identity with access to the mailbox and owner-only grant script.
        with mailbox_client(os.environ["SZZSBJ_WALMART_AUTO_OWNER_REDIS_URL"]) as client:
            while True:
                state = worker.step(client)
                if state == "idle":
                    time.sleep(0.1)
                else:
                    print("WALMART_AUTO_READ=" + state, flush=True)
    except Exception:
        print("WALMART_AUTO_APPROVAL_STOPPED", flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
