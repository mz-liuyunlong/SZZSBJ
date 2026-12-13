"""Explicit, single-store Token Broker acceptance. Never print a token or response."""

from __future__ import annotations

import argparse
import os
import re


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True)
    parser.add_argument("--confirm-token-request", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"(?:HK|CN)[0-9]{4}", args.store):
        raise SystemExit("STORE_INVALID")
    if not args.confirm_token_request:
        raise SystemExit("TOKEN_REQUEST_REQUIRES_OWNER_APPROVAL")

    # Import lazily so the default invocation never initializes the application.
    from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
    from app.integrations.walmart.tencent_api import TencentApiClient
    from app.integrations.walmart.token_client import store_token_invoker

    try:
        identity = CachedScfAssumeRoleIdentity(
            cvm_role=os.environ["SZZSBJ_WALMART_SCF_CVM_ROLE"],
            target_role_arn=os.environ["SZZSBJ_WALMART_SCF_TARGET_ROLE_ARN"],
        ).get_identity()
    except Exception:
        raise SystemExit("STS_IDENTITY=FAIL") from None
    print("STS_IDENTITY=PASS")
    try:
        token = store_token_invoker(
            cloud_api=TencentApiClient(identity),
            store_code=args.store,
            authorized_stores=frozenset({args.store}),
        )
        del token
    except Exception:
        raise SystemExit("TOKEN_BROKER=FAIL") from None
    print("TOKEN_BROKER=PASS")
    print("BUSINESS_REQUESTED=NO")


if __name__ == "__main__":
    main()
