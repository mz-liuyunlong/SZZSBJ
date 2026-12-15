"""Owner-host command, never run with main-host credentials. No provider invocation."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from app.integrations.walmart.cloud_safety import CloudSafetyGate
from app.integrations.walmart.owner_approval import (
    _directory,
    approve_reviewed_event,
    read_private_json,
)
from app.integrations.walmart.public_wire import INLINE_EVENT_MAX
from app.integrations.walmart.unified_api import reviewed_registry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", type=Path, required=True)
    parser.add_argument("--reviewed-digest", required=True)
    parser.add_argument("--store", required=True)
    parser.add_argument("--function", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--shared-policy", action="store_true")
    parser.add_argument("--apply", action="store_true", required=True)
    args = parser.parse_args()
    try:
        directory = _directory(args.event.parent)
        try:
            event = read_private_json(directory, args.event.name, limit=INLINE_EVENT_MAX)
        finally:
            os.close(directory)
        # Reuse the existing TLS, hostname and timeout validation. The independent owner
        # supplies a distinct authorized identity, not the runtime or main-host identity.
        client = CloudSafetyGate.from_env(os.environ)._redis
        try:
            receipt = approve_reviewed_event(
                client,
                event,
                reviewed_digest=args.reviewed_digest,
                public_keys_json=os.environ["SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS"],
                store=args.store,
                function=args.function,
                operation_key=args.operation,
                shared_policy=args.shared_policy,
                trusted_registry=reviewed_registry() if args.shared_policy else None,
            )
        finally:
            client.close()
        print(json.dumps(receipt, sort_keys=True))
        return 0
    except Exception:
        print("WALMART_CLOUD_APPROVAL_DENIED")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
