"""Exercise the isolated Token Broker ZIP without a cloud account or live credentials."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import zipfile

SMOKE = r"""
import json
import os

import httpx

from index import main_handler
from app.integrations.walmart import tencent_api

store = "HK2612"
event = {"version": 1, "operation": "issue_store_token", "store_code": store}
os.environ["SZZSBJ_WALMART_BOUND_STORE"] = store
os.environ["SZZSBJ_WALMART_TOKEN_BROKER_ENABLED"] = "0"
assert main_handler(event, None)["status"] == "TOKEN_BROKER_DISABLED"

os.environ["SZZSBJ_WALMART_TOKEN_BROKER_ENABLED"] = "1"
os.environ["SZZSBJ_WALMART_SECRET_VERSION"] = "v1"
calls = []

class FakeTencentApi:
    def __init__(self, identity):
        pass

    def request(self, service, payload):
        assert service == "ssm"
        assert payload == {"SecretName": "walmart-HK2612", "VersionId": "v1"}
        calls.append("ssm")
        return {"SecretString": json.dumps({
            "WALMART_CLIENT_ID": "synthetic-id",
            "WALMART_CLIENT_SECRET": "synthetic-secret",
            "WALMART_MARKET": "US",
        })}

tencent_api.TencentApiClient = FakeTencentApi
tencent_api.TemporaryTencentIdentity.from_environment = classmethod(lambda cls: object())

original_client = httpx.Client

def mock_http(request):
    assert request.method == "POST"
    assert str(request.url) == "https://marketplace.walmartapis.com/v3/token"
    assert request.content == b"grant_type=client_credentials"
    calls.append("token")
    return httpx.Response(200, json={"access_token": "synthetic-token", "expires_in": 900})

def mock_client(**kwargs):
    assert kwargs.pop("proxy") == "http://10.0.0.1:3128"
    assert kwargs["trust_env"] is False
    assert kwargs["follow_redirects"] is False
    return original_client(transport=httpx.MockTransport(mock_http), **kwargs)

httpx.Client = mock_client
assert main_handler(dict(event, store_code="CN2603"), None)["status"] == "TOKEN_REQUEST_DENIED"
assert main_handler(dict(event, operation="marketplace_call"), None)["success"] is False
assert main_handler(dict(event, debug=True), None)["success"] is False
for routes in ({}, {store: "http://8.8.8.8:3128"}, {store: "https://10.0.0.1:3128"}):
    os.environ["SZZSBJ_WALMART_PRIVATE_PROXIES"] = json.dumps(routes)
    assert main_handler(event, None)["success"] is False
assert calls == []

os.environ["SZZSBJ_WALMART_PRIVATE_PROXIES"] = json.dumps({store: "http://10.0.0.1:3128"})
assert main_handler(event, None) == {
    "success": True, "operation": "issue_store_token", "store_code": store,
    "access_token": "synthetic-token", "expires_in": 900,
}
assert calls == ["ssm", "token"]
print("TOKEN_BROKER_ZIP_SMOKE_OK")
"""


def main() -> None:
    if sys.version_info[:2] != (3, 10):
        raise SystemExit("SCF_TEST_PYTHON310_REQUIRED")
    if len(sys.argv) != 2:
        raise SystemExit("Usage: test_walmart_scf_token_bundle.py <zip>")
    with tempfile.TemporaryDirectory(prefix="walmart-token-bundle-") as temp:
        work = pathlib.Path(temp)
        with zipfile.ZipFile(sys.argv[1]) as bundle:
            names = bundle.namelist()
            if len(names) != len(set(names)) or any(
                pathlib.PurePosixPath(name).is_absolute()
                or ".." in pathlib.PurePosixPath(name).parts
                for name in names
            ):
                raise SystemExit("SCF_ZIP_UNSAFE")
            expected = {
                "app/__init__.py",
                "app/integrations/__init__.py",
                "app/integrations/walmart/__init__.py",
                "app/integrations/walmart/contracts.py",
                "app/integrations/walmart/public_wire.py",
                "app/integrations/walmart/https_transport.py",
                "app/integrations/walmart/tencent_api.py",
                "app/integrations/walmart/tencent_ssm.py",
                "app/integrations/walmart/token_broker.py",
            }
            if {name for name in names if name.startswith("app/")} != expected:
                raise SystemExit("TOKEN_BROKER_BUNDLE_SCOPE_INVALID")
            bundle.extractall(work)
        bootstrap = "import sys; sys.path.insert(0, " + repr(str(work)) + ");\n" + SMOKE
        subprocess.run([sys.executable, "-I", "-c", bootstrap], cwd=work, check=True, timeout=90)


if __name__ == "__main__":
    main()
