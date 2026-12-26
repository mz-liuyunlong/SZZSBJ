"""Verify local conversions for the original run. No remote I/O."""

import csv
import hashlib
import json
from pathlib import Path

from app.integrations.walmart.remote_daily import OUT_NAMES
from app.integrations.walmart.remote_dispatch import DispatchRejected


def _converted_files(
    output_root: Path, manifest: dict[str, object], store_id: str, run_id: str
) -> int | None:
    """Validate existing conversion instead of overwriting or reconverting."""
    day = str(manifest.get("date", "")).replace("-", "")
    if len(day) != 8 or not day.isdecimal():
        raise DispatchRejected("REMOTE_RECOVERY_DATE_INVALID")
    target = output_root / day / "walmart" / store_id / run_id
    if not target.exists():
        return None
    if target.is_symlink() or not target.is_dir():
        raise DispatchRejected("REMOTE_RECOVERY_OUTPUT_INVALID")
    try:
        meta = json.loads((target / "_convert_manifest.json").read_text(encoding="utf-8"))
        if (
            meta.get("run_id") != run_id
            or meta.get("store_id") != store_id
            or meta.get("date") != day
        ):
            raise ValueError
        written = meta["written"]
        expected = {OUT_NAMES[name] + ".csv" for name in manifest["endpoints_requested"]}
        if not isinstance(written, list) or len(written) != len(expected):
            raise ValueError
        if {item["file"] for item in written} != expected:
            raise ValueError
        for item in written:
            name = item["file"]
            path = target / name
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size > 50 * 1024 * 1024
                or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]
            ):
                raise ValueError
            with path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle)
                if not next(reader, None):
                    raise ValueError
                actual_rows = sum(1 for _ in reader)
            if type(item["rows"]) is not int or actual_rows != item["rows"]:
                raise ValueError
        return len(written)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, UnicodeError, csv.Error):
        raise DispatchRejected("REMOTE_RECOVERY_OUTPUT_INVALID") from None
