"""Verify the *built ZIP*, isolated from repo packages, using Python 3.10.

No credentials, cloud accounts, network requests or production writes are used.
"""

from __future__ import annotations

import hashlib
import io
import json
import pathlib
import stat
import subprocess
import sys
import tempfile
import zipfile

from build_walmart_scf_direct_bundle import (
    ENTRYPOINT,
    MODULES,
    REDIS_CA,
    read_redis_ca,
    validate_redis_ca,
)

SMOKE = r"""
import json
import os
import tempfile
import time
from uuid import uuid4

import httpx

from index import main_handler
from app.integrations.walmart import scf_runtime
from app.integrations.walmart.contract_signing import ContractSigner, risk_for
from app.integrations.walmart.contracts import ContractRegistry
from app.integrations.walmart.wfs_catalog import wfs_registry

STORE = "HK2613"
FUNCTION = "szzsbj-walmart-hk2613-executor"
# A new executor must reject legacy events before any credentials are accessed.
os.environ.pop("SZZSBJ_WALMART_CLOUD_SECURITY_MODE", None)
os.environ.pop("SZZSBJ_WALMART_CLOUD_CONTRACT_POLICY_SOURCE", None)
os.environ["SZZSBJ_WALMART_LIVE_MODE"] = "owner-approved-read-only"
os.environ["SZZSBJ_WALMART_BOUND_STORE"] = STORE
assert scf_runtime._contract_policy_source() == "shared"
assert main_handler({"version": 1}, None)["status"] == "WALMART_CLOUD_POLICY_REQUIRED"

os.environ.update({
    "SZZSBJ_WALMART_CLOUD_SECURITY_MODE":"protected-contracts",
    "SZZSBJ_WALMART_BOUND_STORE": STORE,
    "SZZSBJ_WALMART_FUNCTION_NAME": FUNCTION,
    "SZZSBJ_WALMART_LIVE_MODE": "owner-approved-read-only",
    scf_runtime.EGRESS_MODE_ENV:"direct-vpc-protected",
    scf_runtime.DIRECT_PROTECTED_APPROVED_ENV:"1",
    "SZZSBJ_WALMART_MAX_RISK": "read",
    "SZZSBJ_WALMART_SECRET_VERSION": "v1",
})
assert main_handler({"operation": "health"}, None)["success"] is True

class FakeTencentApi:
    def __init__(self, identity):
        pass
    def request(self, service, payload):
        assert service == "ssm"
        assert payload["SecretName"] == "walmart-" + STORE
        return {"SecretString": json.dumps({
            "WALMART_CLIENT_ID": "test-only",
            "WALMART_CLIENT_SECRET": "test-only",
            "WALMART_MARKET": "US"
        })}

scf_runtime.TencentApiClient = FakeTencentApi
scf_runtime.TemporaryTencentIdentity.from_environment = classmethod(lambda cls: object())

requests = []
original_client = httpx.Client
def fake_http(request):
    requests.append((request.method, request.url.host, request.url.path))
    assert request.url.host == "marketplace.walmartapis.com"
    if request.url.path == "/v3/token":
        return httpx.Response(200, json={"access_token": "test-token"})
    assert request.method=="GET"
    return httpx.Response(200, json={"items": [{"test": True}]})
def fake_client(**kwargs):
    assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
    assert kwargs.pop("proxy", None) is None
    assert kwargs.pop("transport", None) is None
    return original_client(transport=httpx.MockTransport(fake_http), **kwargs)
httpx.Client = fake_client

for old in (1,2,4):
    assert not main_handler({"version":old,"operation":"marketplace_call"},None)["success"]
assert not requests
import hashlib

class ReadGate:
    def seller_pin(self, store):
        return hashlib.sha256(b"test-only").hexdigest().encode()
    def admit(self,*args,**kwargs):
        pass
scf_runtime.CloudSafetyGate.from_env=lambda env: ReadGate()
claims_dir = tempfile.TemporaryDirectory()
os.environ["SZZSBJ_WALMART_REPLAY_DIR"]=claims_dir.name
# Signed v3 calls all four reviewed read contracts without cloud allowlist changes.
keys = frozenset({"wfs_inventory", "inbound_shipments", "inbound_shipment_items", "inventory_log"})
from dataclasses import replace
wfs=wfs_registry(approved_keys=keys)
limits={"wfs_inventory":100,"inbound_shipments":32,"inbound_shipment_items":300,"inventory_log":500}
registry=ContractRegistry(tuple(replace(wfs.get(k),rate_rules=[
    {"group":"provider_"+k,"limit":limits[k],"window_ms":60000}
]) for k in sorted(keys)))
signer = ContractSigner.generate(kid="scf-smoke", registry=registry)
os.environ["SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS"] = json.dumps({
    signer.kid: signer.public_key_b64()
})

def event_for(key, params, body=None, approval_ref=None, uid="sync"):
    req = registry.prepare(key, params=params, body=body, allow_writes=True)
    auth = signer.sign(
        store_code=STORE, function_name=FUNCTION, contract=req.contract,
        method=req.method, path=req.path, params=req.params or {},
        body=req.body, response_kind=req.response_kind,
        actor={"kind": "system", "uid": uid},
        approval_ref=approval_ref, ttl_seconds=120,
        issued_at=int(time.time()), request_id=uuid4().hex,
    )
    return {
        "version": 3, "operation": "marketplace_call", "store_code": STORE,
        "function_name": FUNCTION, "contract": dict(req.contract),
        "method": req.method, "path": req.path, "params": dict(req.params or {}),
        "body": req.body, "accept": req.response_kind,
        "risk": risk_for(req.method, key), "approval_ref": approval_ref,
        "actor": {"kind": "system", "uid": uid}, "auth": auth,
    }

samples = {
    "wfs_inventory": {"limit": 1},
    "inbound_shipments": {
        "fromCreateDate": "2026-10-01T00:00:00.000Z",
        "toCreateDate": "2026-10-02T23:59:59.999Z",
    },
    "inbound_shipment_items": {"shipmentId": "sample-shipment"},
    "inventory_log": {"gtin": "12345678901234", "startDate": "2026-10-01", "endDate": "2026-10-31"},
}
for key, params in samples.items():
    signed = event_for(key, params)
    result = main_handler(signed, {"function_version":"12"})
    assert result.get("success") is True, (key, result)
    assert result["protocol"] == 3
    assert result["api_key"] == key
    assert main_handler(signed, None)["status"] == "WALMART_SIGNATURE_REPLAYED"
    modified = dict(signed, store_code="CN2603")
    assert main_handler(modified, None)["success"] is False

# A write-shaped signed request cannot be executed in read-only direct mode.
assert scf_runtime._max_risk_from_env(False) == "read"
assert len([p for p in requests if p[0] == "GET"]) == 4
os.environ["SZZSBJ_WALMART_LIVE_MODE"] = scf_runtime.LIVE_MODE_READ_WRITE
os.environ[scf_runtime.MAX_RISK_ENV] = "write"
from app.integrations.walmart import file_stage
from unittest.mock import patch
from contextlib import contextmanager
stage_cache = {}
class SmokeStage:
    def set(self, key, value, **options):
        assert options["nx"] and key not in stage_cache
        stage_cache[key] = value
        return True
    def get(self, key):
        return stage_cache.get(key)
@contextmanager
def staged(*, role, bound_store):
    yield file_stage.RedisFileStage(SmokeStage(), role=role, bound_store=bound_store)
with patch.object(file_stage, "required_stage", staged):
    signed = event_for("wfs_inventory", samples["wfs_inventory"], uid="enrollment",
                       approval_ref="enrollment:files:"+"a"*32)
    rid = signed["auth"]["request_id"]
    file_stage.probe_upload(STORE, rid, executor=False)
    with patch.dict(os.environ, {
        "SZZSBJ_WALMART_STORE_REPLAY":"1",
        "SZZSBJ_WALMART_FILE_STAGE_APPROVED":"1",
        "SZZSBJ_WALMART_FILE_STAGE_REDIS_URL":"rediss://wmt-hk2613-files:test@localhost:6383/0",
        "SZZSBJ_WALMART_CLOUD_SECURITY_REDIS_URL":"rediss://wmt-hk2613-gate:test@localhost:6382/0",
        scf_runtime.REPLAY_REDIS_ENV:"rediss://wmt-hk2613-replay:test@localhost:6382/0",
    }), patch.object(scf_runtime,"_REPLAY_CACHE",{}), patch("redis.Redis.from_url",
        return_value=SmokeStage()):
        assert not main_handler(signed, {"function_version":"12"})["success"]
        del os.environ[scf_runtime.REPLAY_DIR_ENV]
        result = main_handler(signed, {"function_version":"12"})
    assert result.get("success"), result
    assert result["executor_version"] == "12"
    assert result["seller_client_sha256"]==hashlib.sha256(b"test-only").hexdigest()
    assert result["probe_id"]==rid
    assert file_stage.read_response(STORE, rid, result["stage_proof"]) == [STORE, rid, "write"]
from dataclasses import replace
from app.integrations.walmart.wfs_write_catalog import wfs_write_registry
from app.integrations.walmart.cloud_contracts import builtin_for

keys = frozenset({"wfs_inbound_preview", "wfs_inbound_shipment_create"})
# The main gateway signs these packaged limits. Keep its rate catalog out of the ZIP.
wfs = wfs_write_registry(approved_keys=keys)
expected_rates = {
    "wfs_inbound_preview": [
        {"group": "provider_wfs_inbound_preview", "limit": 60, "window_ms": 3600000}
    ],
    "wfs_inbound_shipment_create": [
        {"group": "provider_wfs_inbound_shipment_create", "limit": 500, "window_ms": 60000}
    ],
}
registry = ContractRegistry(tuple(
    replace(wfs.get(k), rate_rules=expected_rates[k]) for k in sorted(keys)
))
signer = ContractSigner.generate(kid="wfs-smoke", registry=registry)
os.environ.update({
    "SZZSBJ_WALMART_CLOUD_SECURITY_MODE": "protected-contracts",
    scf_runtime.CONTRACT_POLICY_SOURCE_ENV: "shared",
    scf_runtime.PUBLIC_KEYS_ENV: json.dumps({signer.kid: signer.public_key_b64()}),
    "SZZSBJ_WALMART_LIVE_MODE": scf_runtime.LIVE_MODE_READ_WRITE,
    scf_runtime.MAX_RISK_ENV: "write",
})
os.environ.pop("SZZSBJ_WALMART_APPROVED_READ_KEYS", None)
order = {
    "inboundOrderId": "PMC-TEST-HK2613-123456789012",
    "returnAddress": {"addressLine1": "1 Test St", "city": "Test", "stateCode": "CA",
                      "countryCode": "US", "postalCode": "90001"},
    "orderItems": [{"productId": "00012345678905", "productType": "GTIN", "sku": "TEST",
                    "itemDesc": "Test", "itemQty": 20, "vendorPackQty": 4, "innerPackQty": 5,
                    "expectedDeliveryDate": "2027-01-13T00:00:00.000Z"}],
}
shipment = {"shipmentId": "TEST123",
            "shipmentItems": [{"itemQty": 20}]}
preview = {"inboundOrderId": order["inboundOrderId"], "previews": [{
    "previewType": "selfMirroring", "preview": [{"shipNode": "TEST",
    "shipmentItems": [{"vendorSku": "TEST", "productId": "00012345678905", "itemQty": 20}]}]}]}

admissions = []
class SyntheticGate:
    def seller_pin(self, store):
        return hashlib.sha256(b"test-only").hexdigest().encode()
    def admit(self, request_id, *, key_id, approval_digest, contract_scope, rate_rules):
        assert rate_rules == signed["contract"]["rate_rules"] == expected_rates[key]
        assert request_id == signed["auth"]["request_id"] and key_id == signer.kid
        assert approval_digest == scf_runtime.sha256_hex(signed)
        assert contract_scope == scf_runtime.shared_contract_scope(STORE, signed["contract"])
        admissions.append(request_id)

class SyntheticTransport:
    def execute(self, *, store_code, request):
        assert store_code == STORE and request.key == key and request.body == body
        return 200, response

scf_runtime.CloudSafetyGate.from_env = lambda env: SyntheticGate()
scf_runtime._transport_from_env = lambda **kwargs: SyntheticTransport()
with tempfile.TemporaryDirectory() as claims:
    os.environ["SZZSBJ_WALMART_REPLAY_DIR"] = claims
    scf_runtime._REPLAY_CACHE.clear()
    for key, body, record in [
        ("wfs_inbound_preview", {"header": {"headerAttributes": {}}, "payload": order}, preview),
        ("wfs_inbound_shipment_create", order, shipment),
    ]:
        admissions.clear()
        signed = event_for(key, None, body, "wfs-smoke:1")
        assert builtin_for(signed["contract"]).key == key
        response = {"status": "OK", "payload": [record]}
        result = main_handler(signed, None)
        assert result.get("status_code") == 200 and result.get("data") == response, (key, result)
        assert main_handler(signed, None)["status"] == "WALMART_SIGNATURE_REPLAYED"
        assert admissions == [signed["auth"]["request_id"]]
print("SCF_WFS_PREVIEW_CREATE_OK: 4 cartons, 20 units, synthetic provider")
print("SCF_PY310_ZIP_SMOKE_OK: signed V3 only")
"""


def verify_archive(bundle: zipfile.ZipFile) -> None:
    """Compare the built application's exact source scope with this checkout."""
    infos = bundle.infolist()
    names = [info.filename for info in infos]
    if len(names) != len(set(names)) or sum(info.file_size for info in infos) > 256 * 1024**2:
        raise SystemExit("SCF_ZIP_UNSAFE")
    for info in infos:
        name = pathlib.PurePosixPath(info.filename)
        if (
            name.is_absolute()
            or ".." in name.parts
            or name.as_posix() != info.filename
            or "\\" in info.filename
            or stat.S_ISLNK(info.external_attr >> 16)
        ):
            raise SystemExit("SCF_ZIP_UNSAFE")
        lower = name.name.lower()
        if (
            lower == ".env"
            or lower.startswith(".env.")
            or name.suffix.lower() in {".key", ".p12", ".pfx"}
            or (
                name.suffix.lower() == ".pem"
                and name != pathlib.PurePosixPath("certifi/cacert.pem")
            )
        ):
            raise SystemExit("SCF_UNEXPECTED_SENSITIVE_FILE")
    if REDIS_CA not in names:
        raise SystemExit("SCF_REDIS_CA_MISSING")
    if any(n.startswith("redis-ca/") and n != REDIS_CA for n in names):
        raise SystemExit("SCF_REDIS_CA_UNEXPECTED")
    validate_redis_ca(bundle.read(REDIS_CA))
    source = pathlib.Path(__file__).resolve().parents[1] / "app/integrations/walmart"
    prefix = "app/integrations/walmart/"
    initializers = {
        "app/__init__.py",
        "app/integrations/__init__.py",
        prefix + "__init__.py",
    }
    expected = initializers | {prefix + name for name in MODULES}
    if {name for name in names if name.startswith("app/")} != expected:
        raise SystemExit("SCF_BUNDLE_SCOPE_INVALID")
    hashes = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in MODULES}
    manifest = {"runtime": "python3.10", "handler": "index.main_handler", "modules": hashes}
    try:
        actual = json.loads(bundle.read("SCF_BUILD_MANIFEST.json"))
        if actual != manifest or bundle.read("index.py") != ENTRYPOINT.encode():
            raise SystemExit("SCF_BUNDLE_MANIFEST_INVALID")
        if any(
            bundle.read(name) != b'"""Dedicated SCF deployment package."""\n'
            for name in initializers
        ):
            raise SystemExit("SCF_BUNDLE_INITIALIZER_INVALID")
        if any(
            hashlib.sha256(bundle.read(prefix + name)).hexdigest() != digest
            for name, digest in hashes.items()
        ):
            raise SystemExit("SCF_BUNDLE_SOURCE_MISMATCH")
    except (KeyError, ValueError, UnicodeError):
        raise SystemExit("SCF_BUNDLE_MANIFEST_INVALID") from None


def verify_rejection_cases(bundle: zipfile.ZipFile) -> None:
    """Synthetic tampering tests; no untrusted content is imported or executed."""
    members = {
        name: bundle.read(name)
        for name in bundle.namelist()
        if name.startswith("app/") or name in {REDIS_CA, "index.py", "SCF_BUILD_MANIFEST.json"}
    }
    cases = (
        (REDIS_CA, None, "SCF_REDIS_CA_MISSING"),
        (REDIS_CA, b"invalid", "SCF_REDIS_CA_INVALID"),
        (REDIS_CA, members[REDIS_CA] * 2, "SCF_REDIS_CA_INVALID"),
        ("redis-ca/2e07983c.1", members[REDIS_CA], "SCF_REDIS_CA_UNEXPECTED"),
        ("app/__init__.py", b"# unexpected initializer", "SCF_BUNDLE_INITIALIZER_INVALID"),
        ("app/integrations/walmart/__init__.py", b"# changed", "SCF_BUNDLE_INITIALIZER_INVALID"),
        (
            "app/integrations/walmart/scf_runtime.py",
            b"# changed runtime",
            "SCF_BUNDLE_SOURCE_MISMATCH",
        ),
        ("app//unexpected.py", b"# invalid path", "SCF_ZIP_UNSAFE"),
        ("secrets/.env.test", b"synthetic", "SCF_UNEXPECTED_SENSITIVE_FILE"),
    )
    for name, content, expected in cases:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as altered:
            for member, raw in (members | {name: content}).items():
                if raw is not None:
                    altered.writestr(member, raw)
        with zipfile.ZipFile(buffer) as altered:
            try:
                verify_archive(altered)
            except SystemExit as error:
                if str(error) != expected:
                    raise SystemExit("SCF_NEGATIVE_TEST_WRONG_FAILURE") from None
            else:
                raise SystemExit("SCF_NEGATIVE_TEST_UNEXPECTED_ACCEPT")


def main() -> None:
    if sys.version_info[:2] != (3, 10):
        raise SystemExit("SCF_TEST_PYTHON310_REQUIRED")
    if len(sys.argv) != 2:
        raise SystemExit("Usage: test_walmart_scf_direct_bundle.py <zip>")
    archive = pathlib.Path(sys.argv[1]).resolve()
    if not archive.is_file():
        raise SystemExit("SCF_ZIP_NOT_FOUND")
    with tempfile.TemporaryDirectory(prefix="szzsbj-scf-py310-") as temp:
        work = pathlib.Path(temp)
        try:
            read_redis_ca(work)
        except SystemExit as error:
            if str(error) != "SCF_REDIS_CA_MISSING":
                raise
        else:
            raise SystemExit("SCF_MISSING_CA_ACCEPTED")
        with zipfile.ZipFile(archive) as bundle:
            verify_archive(bundle)
            verify_rejection_cases(bundle)
            bundle.extractall(work)
        # Exercise the extracted hash directory without the runner's default trust store.
        subprocess.run(
            ["openssl", "verify", "-no-CAfile", "-CApath", "redis-ca", "-check_ss_sig", REDIS_CA],
            cwd=work,
            check=True,
        )
        print("SCF_ZIP_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
        # Isolated mode prevents an accidentally installed backend app from hiding
        # missing modules in this zip. It also disables user site packages and PYTHONPATH.
        bootstrap = "import sys; sys.path.insert(0, " + repr(str(work)) + ");\n" + SMOKE
        subprocess.run([sys.executable, "-I", "-c", bootstrap], cwd=work, check=True, timeout=90)


if __name__ == "__main__":
    main()
