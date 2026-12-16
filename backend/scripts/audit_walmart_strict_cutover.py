"""Read-only strict cutover blocker inventory; never connect or change configuration."""

from __future__ import annotations

import os
from collections.abc import Mapping

# The current source tree still contains these unsigned worker implementations.
# This must be removed only when the corresponding implementation is accepted,
# not because a deployment operator sets a flag or hides a configured store.
UNMIGRATED_LANES = ("PMC_WFS_CREATION", "WFS_FEE_REPORTS", "REMOTE_COLLECTION")


def assess(env: Mapping[str, str]) -> dict[str, bool]:
    """Report only booleans, never store mappings, routes, keys or tokens."""
    return {
        "PMC_WFS_CREATION": (
            env.get("WFS_CREATION_MODE", "off").strip().lower() in {"single", "batch"}
            and env.get("SZZSBJ_WALMART_WFS_ROUTE", "").strip() == "store-server"
        ),
        "WFS_FEE_REPORTS": bool(env.get("FINANCE_WFS_REPORT_STORES", "").strip()),
        "REMOTE_COLLECTION": env.get("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED") == "1",
    }


def main() -> None:
    enabled = assess(os.environ)
    for lane in UNMIGRATED_LANES:
        print(f"{lane}_V3_MIGRATED=NO")
        print(f"{lane}_ENV_CONFIGURED={'YES' if enabled[lane] else 'NO'}")
    print("STRICT_CUTOVER_READY=NO")
    print("LIVE_CLOUD_ACCEPTANCE=NOT_RUN")
    print("PRODUCTION_CHANGED=NO")
    raise SystemExit(1)


if __name__ == "__main__":
    main()
