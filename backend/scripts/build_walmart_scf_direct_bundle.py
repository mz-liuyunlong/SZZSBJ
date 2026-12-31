"""Build isolated Python 3.10 Tencent SCF executor ZIPs.

Usage (under Python 3.10):
    python -m pip install -r backend/scf-direct-readonly-requirements.txt --target /tmp/scf-stage
    python backend/scripts/build_walmart_scf_direct_bundle.py \
        --stage /tmp/scf-stage --output backend/dist/scf.zip

The target directory must contain only wheel dependencies before this command.
The script intentionally shadows app/__init__.py, whose full backend bootstrap
is NOT part of the cloud function.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
import ssl
import sys
import zipfile

MODULES = (
    "_catalog_base.py",
    "client.py",
    "cloud_contracts.py",
    "cloud_executor.py",
    "cloud_safety.py",
    "contract_signing.py",
    "contracts.py",
    "direct_readonly_transport.py",
    "feeds_catalog.py",
    "file_stage.py",
    "generic_executor.py",
    "generic_protocol.py",
    "generic_transport.py",
    "growth_catalog.py",
    "https_transport.py",
    "insights_catalog.py",
    "marketplace_catalog.py",
    "misc_catalog.py",
    "operations_catalog.py",
    "payment_catalog.py",
    "planner.py",
    "store_routes.json",
    "public_wire.py",
    "recon_catalog.py",
    "reports_catalog.py",
    "returns_catalog.py",
    "sem_catalog.py",
    "scf_bridge.py",
    "scf_runtime.py",
    "tencent_api.py",
    "tencent_ssm.py",
    "wfs_catalog.py",
    "wfs_write_catalog.py",
)
PACKAGE = pathlib.Path("app/integrations/walmart")
ENTRYPOINT = "from app.integrations.walmart.scf_runtime import main_handler\n"
ZIP_TIMESTAMP = (2020, 1, 1, 0, 0, 0)
MAX_ZIP_BYTES = 50 * 1024 * 1024


# Public trust anchor only. Rotate the certificate, OpenSSL subject hash and DER pin together.
REDIS_CA = "redis-ca/2e07983c.0"
REDIS_CA_SHA256 = "c5665dfb4e10fb63e480a3839162ee6802ece180424dfc1675f182192ca38b33"


def validate_redis_ca(raw: bytes) -> None:
    try:
        der = ssl.PEM_cert_to_DER_cert(raw.decode("ascii"))
    except ValueError:
        raise SystemExit("SCF_REDIS_CA_INVALID") from None
    # Reject appended material even when the PEM decoder tolerates it.
    if (
        hashlib.sha256(der).hexdigest() != REDIS_CA_SHA256
        or ssl.DER_cert_to_PEM_cert(der).encode("ascii") != raw
    ):
        raise SystemExit("SCF_REDIS_CA_INVALID")


def read_redis_ca(directory: pathlib.Path) -> bytes:
    path = directory / REDIS_CA
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise SystemExit("SCF_REDIS_CA_MISSING")
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    validate_redis_ca(raw)
    return raw


def main() -> None:
    if sys.version_info[:2] != (3, 10):
        raise SystemExit("SCF_BUILD_PYTHON310_REQUIRED")
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", type=pathlib.Path, required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--kind", choices=("executor",), default="executor")
    args = parser.parse_args()
    repo = pathlib.Path(__file__).resolve().parents[2]
    stage = args.stage.resolve()
    if (
        not stage.is_dir()
        or not (stage / "httpx").is_dir()
        or not (stage / "cryptography").is_dir()
    ):
        raise SystemExit("SCF_DEPENDENCIES_MISSING")
    if stage == repo or repo in stage.parents:
        raise SystemExit("SCF_STAGE_MUST_BE_OUTSIDE_REPO")
    source = repo / "backend" / PACKAGE
    if not source.is_dir():
        raise SystemExit("SCF_SOURCE_MISSING")

    # Require a fresh dependency stage for every build.
    if (stage / "app").exists() or (stage / "index.py").exists():
        raise SystemExit("SCF_STAGE_MUST_CONTAIN_ONLY_DEPENDENCIES")

    ca_dir = stage / "redis-ca"
    if ca_dir.exists() or ca_dir.is_symlink():
        raise SystemExit("SCF_REDIS_CA_STAGE_CONFLICT")
    ca = read_redis_ca(pathlib.Path(__file__).resolve().parent)
    ca_dir.mkdir()
    (stage / REDIS_CA).write_bytes(ca)

    # Explicit source allowlist, no backend/__init__ side effects or live secrets.
    manifest = {"runtime": "python3.10", "handler": "index.main_handler", "modules": {}}
    for init in (
        "app/__init__.py",
        "app/integrations/__init__.py",
        "app/integrations/walmart/__init__.py",
    ):
        dest = stage / init
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('"""Dedicated SCF deployment package."""\n', encoding="utf-8")
    for name in MODULES:
        raw = (source / name).read_bytes()
        if name == "store_routes.json":
            json.loads(raw)
        else:
            compile(raw, str(PACKAGE / name), "exec", dont_inherit=True)
        path = stage / PACKAGE / name
        shutil.copyfile(source / name, path)
        manifest["modules"][name] = hashlib.sha256(raw).hexdigest()
    (stage / "index.py").write_text(ENTRYPOINT, encoding="utf-8")
    (stage / "SCF_BUILD_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    out = args.output.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if stage == out or stage in out.parents:
        raise SystemExit("SCF_ZIP_MUST_BE_OUTSIDE_STAGE")
    banned = (".env", ".key", ".p12", ".pfx")
    allowed_ca = pathlib.PurePosixPath("certifi/cacert.pem")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(stage.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(stage)
            if "__pycache__" in relative.parts or relative.suffix == ".pyc":
                continue
            if any(str(relative).endswith(suffix) for suffix in banned) or (
                relative.suffix.lower() == ".pem" and relative != allowed_ca
            ):
                raise SystemExit("SCF_UNEXPECTED_SENSITIVE_FILE")
            info = zipfile.ZipInfo(relative.as_posix(), ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(
                info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
            )
    if out.stat().st_size > MAX_ZIP_BYTES:
        out.unlink()
        raise SystemExit("SCF_BUNDLE_SIZE_EXCEEDED")
    print("SCF_ZIP_OK", out.name, out.stat().st_size, "bytes", len(MODULES), "source modules")


if __name__ == "__main__":
    main()
