"""Controlled terminal entry. No API, default write, or automation hook."""

import argparse
import json
import sys
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path

from sqlalchemy import create_engine

from app.core.api import ApiError
from app.core.config import get_database_url
from app.modules.iam.phase1_batch import Approval
from app.modules.iam.phase1_plan import Blocked, require

from .correction_batch import run
from .correction_plan import CorrectionManifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", nargs="?", default="plan", choices=["plan", "apply", "verify", "rollback"]
    )
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    manifest = CorrectionManifest.model_validate_json(args.manifest.read_bytes())
    approval = None
    if args.mode in {"apply", "rollback"}:
        from app.core.config import get_settings

        require(get_settings().app_env.value == "test", "historical-writes-disabled")
        require(sys.stdin.isatty() and sys.stderr.isatty(), "interactive-terminal-required")
        warnings.simplefilter("error", GetPassWarning)
        proof = input("Confirm mode:batch:approved-plan-digest > ").strip()
        approval = Approval(getpass("Operator session > "), getpass("Reviewer session > "), proof)
    engine = create_engine(get_database_url(), hide_parameters=True)
    try:
        report = run(engine, args.mode, manifest, approval)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 3 if report.get("exact") is False else 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Blocked as err:
        print(f"BLOCKED {err}", file=sys.stderr)
        sys.exit(2)
    except ApiError:
        print("BLOCKED invalid evidence, authority or month", file=sys.stderr)
        sys.exit(2)
    except Exception as err:
        print(f"FAILED {type(err).__name__} — verify before retry", file=sys.stderr)
        sys.exit(1)
