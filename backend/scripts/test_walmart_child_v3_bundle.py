"""Verify both dedicated child V3 artifacts with isolated Python 3.10 imports."""

from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile
import zipfile

from build_walmart_scf_direct_bundle import (
    CHILD_GRANT_ENTRYPOINT,
    CHILD_GRANT_MODULES,
    CHILD_WORKER_ENTRYPOINT,
    CHILD_WORKER_MODULES,
)

PREFIX = "app/integrations/walmart/"
SOURCE = pathlib.Path(__file__).resolve().parents[1] / PREFIX


def check(path: str, *, broker: bool) -> None:
    modules = CHILD_GRANT_MODULES if broker else CHILD_WORKER_MODULES
    entrypoint = CHILD_GRANT_ENTRYPOINT if broker else CHILD_WORKER_ENTRYPOINT
    handler = "index.main_handler" if broker else "index.main"
    initializers = {"app/__init__.py", "app/integrations/__init__.py", PREFIX + "__init__.py"}
    with tempfile.TemporaryDirectory(prefix="walmart-child-v3-") as temp:
        work = pathlib.Path(temp)
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or any(
                pathlib.PurePosixPath(name).is_absolute()
                or ".." in pathlib.PurePosixPath(name).parts
                for name in names
            ):
                raise SystemExit("SCF_ZIP_UNSAFE")
            expected = initializers | {PREFIX + name for name in modules}
            if {name for name in names if name.startswith("app/")} != expected:
                raise SystemExit("WALMART_CHILD_BUNDLE_SCOPE_INVALID")
            hashes = {
                name: hashlib.sha256((SOURCE / name).read_bytes()).hexdigest() for name in modules
            }
            manifest = {"runtime": "python3.10", "handler": handler, "modules": hashes}
            if (
                json.loads(archive.read("SCF_BUILD_MANIFEST.json")) != manifest
                or archive.read("index.py") != entrypoint.encode()
                or any(
                    hashlib.sha256(archive.read(PREFIX + name)).hexdigest() != digest
                    for name, digest in hashes.items()
                )
            ):
                raise SystemExit("WALMART_CHILD_BUNDLE_INVALID")
            archive.extractall(work)
        script = "import sys; sys.path.insert(0, " + repr(str(work)) + ")\n"
        if broker:
            script += """
import os
from index import main_handler
os.environ["SZZSBJ_WALMART_BOUND_STORE"] = "HK2612"
raw = {"version": 1, "operation": "issue_store_token", "store_code": "HK2612"}
os.environ["SZZSBJ_WALMART_CHILD_GRANT_ENABLED"] = "0"
assert main_handler(raw, None)["status"] == "WALMART_CHILD_BROKER_DISABLED"
os.environ["SZZSBJ_WALMART_CHILD_GRANT_ENABLED"] = "1"
assert main_handler(raw, None)["status"] == "WALMART_CHILD_ADMISSION_DENIED"
"""
        else:
            script += """
from index import main
from app.integrations.walmart.store_server.child_worker_runtime import handle
assert callable(main)
assert handle(b'not-json')["success"] is False
"""
        subprocess.run([sys.executable, "-I", "-c", script], cwd=work, check=True, timeout=90)


def main() -> None:
    if sys.version_info[:2] != (3, 10) or len(sys.argv) != 3:
        raise SystemExit("WALMART_CHILD_PY310_AND_TWO_BUNDLES_REQUIRED")
    check(sys.argv[1], broker=True)
    check(sys.argv[2], broker=False)
    print("WALMART_CHILD_V3_BUNDLES_SMOKE_OK")


if __name__ == "__main__":
    main()
