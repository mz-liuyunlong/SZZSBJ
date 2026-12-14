"""Read only the configured aggregate budget settings; never connect to Redis."""

from __future__ import annotations

import os

from app.integrations.walmart.request_budget import RequestBudgetError, parse_budget_config


def main() -> None:
    try:
        config = parse_budget_config(os.environ)
    except RequestBudgetError:
        print("BUDGET_CONFIG=INVALID")
        raise SystemExit(1) from None
    print("BUDGET_CONFIG=" + ("ABSENT" if config is None else "STATIC_VALID"))
    print("REDIS_CONNECTED=NO")
    print("SHARED_STATE_VERIFIED=NO")
    print("ACTIVATION_APPROVED=NO")
    if config is None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
