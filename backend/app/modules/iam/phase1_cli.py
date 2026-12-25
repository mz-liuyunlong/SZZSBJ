"""Run with python -m app.modules.iam.phase1_cli. Read-only by default."""

import argparse
import json
import re
import sys
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_database_url, get_settings

from .phase1_batch import Approval, execute
from .phase1_plan import Blocked, Manifest, require


def run(engine, mode, manifest, batch, approval=None):
    require(re.fullmatch(r"RBAC511-[A-Za-z0-9_-]{1,40}", batch), "invalid-batch")
    require(manifest.environment == get_settings().app_env.value, "environment")
    with Session(engine) as s, s.begin():
        result = execute(s, mode, manifest, batch, approval)
    if result.get("changed"):
        with Session(engine) as s, s.begin():
            confirmed = execute(s, "verify", manifest, batch)
            require(
                confirmed["logical"] == result["logical"]
                and confirmed["status"] == result["status"]
                and confirmed["finance_matches"],
                "committed-recheck-failed",
            )
        result["verified"] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        nargs="?",
        default="plan",
        choices=["inventory", "plan", "verify", "apply", "rollback"],
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--batch", required=True)
    args = parser.parse_args()
    approval = None
    if args.mode in ("apply", "rollback"):
        require(sys.stdin.isatty() and sys.stderr.isatty(), "interactive-terminal-required")
        warnings.simplefilter("error", GetPassWarning)
        confirmation = input("Confirm mode:batch:approved-plan-digest > ").strip()
        approval = Approval(
            getpass("Operator session > "), getpass("Independent reviewer session > "), confirmation
        )
    manifest = Manifest.model_validate_json(args.manifest.read_bytes())
    engine = create_engine(get_database_url(), hide_parameters=True)
    try:
        result = run(engine, args.mode, manifest, args.batch, approval)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("finance_matches") is False or (
            manifest.template != "rbac511-v2.2"
            and args.mode in ("verify", "plan")
            and result["finance"]["uncovered"]
        ):
            return 3
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Blocked as exc:
        print(f"BLOCKED {exc}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:
        # Do not emit manifests, session material, SQL parameters or traceback.
        print(f"FAILED {type(exc).__name__} — verify batch before retry", file=sys.stderr)
        sys.exit(1)
