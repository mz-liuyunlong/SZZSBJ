"""Transport tests: fake HTTP client, no DNS, SSM, or Walmart I/O."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import httpx
import pytest

from app.integrations.walmart.contracts import PreparedRequest
from app.integrations.walmart.https_transport import (
    ClientCredentials,
    TransportRejected,
    WalmartHttpsTransport,
)


def _zip_bytes(content: bytes) -> bytes:
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("report.txt", content)
    return result.getvalue()


class FakeSecretResolver:
    def get_store_credentials(self, store_code: str) -> ClientCredentials:
        assert store_code == "HK2615"
        return ClientCredentials(client_id="fake-id", client_secret="fake-secret")


class FakeResponse:
    def __init__(self, status: int, value: dict[str, Any]) -> None:
        self.status_code = status
        self._value = value
        self.content = b"{}"

    def json(self) -> dict[str, Any]:
        return self._value


class FakeClient:
    instances: list[FakeClient] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.instances.append(self)

    def __enter__(self) -> FakeClient:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(("POST", url, kwargs))
        return FakeResponse(200, {"access_token": "synthetic-token"})

    def stream(self, method: str, url: str, **kwargs: Any) -> FakeStream:
        self.calls.append((method, url, kwargs))
        if url.endswith("/v3/token"):
            return FakeStream(200, b'{"access_token":"synthetic-token"}')
        return FakeStream(200, b'{"items":[]}')


class FakeStream:
    def __init__(self, status: int, body: bytes) -> None:
        self.status_code = status
        self.body = body

    def __enter__(self) -> FakeStream:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def iter_bytes(self) -> list[bytes]:
        return [self.body]


def fake_request() -> PreparedRequest:
    return PreparedRequest(
        key="listItems",
        method="GET",
        path="/v3/items",
        query={"limit": 20},
        body=None,
        is_write=False,
    )


def test_private_proxy_and_token_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeClient.instances.clear()
    monkeypatch.setattr(httpx, "Client", FakeClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
    )
    status, data = transport.execute(store_code="HK2615", request=fake_request())
    assert status == 200
    assert data == {"items": []}
    client = FakeClient.instances[0]
    assert client.kwargs["proxy"] == "http://10.3.4.5:3128"
    assert client.kwargs["trust_env"] is False
    assert client.kwargs["follow_redirects"] is False
    assert [call[1] for call in client.calls] == [
        "https://marketplace.walmartapis.com/v3/token",
        "https://marketplace.walmartapis.com/v3/items",
    ]
    assert "WM_SEC.ACCESS_TOKEN" in client.calls[1][2]["headers"]


def test_missing_store_proxy_rejected_before_credentials() -> None:
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
    )
    with pytest.raises(TransportRejected, match="WALMART_PRIVATE_EGRESS_REQUIRED"):
        transport.execute(store_code="CN2502", request=fake_request())


@pytest.mark.parametrize(
    ("response_kind", "body"),
    [
        ("json", b'{"message":"fake-secret"}'),
        ("pdf", b"%PDF-1.7 fake-secret"),
    ],
)
def test_protected_packaged_success_rejects_credential_values(
    monkeypatch: pytest.MonkeyPatch, response_kind: str, body: bytes
) -> None:
    class EchoClient(FakeClient):
        def stream(self, method: str, url: str, **kwargs: Any) -> FakeStream:
            self.calls.append((method, url, kwargs))
            if url.endswith("/v3/token"):
                return FakeStream(200, b'{"access_token":"synthetic-token"}')
            return FakeStream(200, body)

    FakeClient.instances.clear()
    monkeypatch.setattr(httpx, "Client", EchoClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
        protected_contracts=True,
    )
    request = PreparedRequest(
        key="listItems",
        method="GET",
        path="/v3/items",
        query={},
        body=None,
        is_write=False,
        response_kind=response_kind,
    )
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_SENSITIVE"):
        transport.execute(store_code="HK2615", request=request)


@pytest.mark.parametrize(
    "body",
    [
        b'{"message":"fake-secret"}',
        b"provider error: fake-secret",
        b"provider error: fake%2Dsecret",
    ],
)
def test_protected_packaged_error_rejects_credential_values(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    class EchoErrorClient(FakeClient):
        def stream(self, method: str, url: str, **kwargs: Any) -> FakeStream:
            self.calls.append((method, url, kwargs))
            if url.endswith("/v3/token"):
                return FakeStream(200, b'{"access_token":"synthetic-token"}')
            return FakeStream(403, body)

    FakeClient.instances.clear()
    monkeypatch.setattr(httpx, "Client", EchoErrorClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
        pass_provider_errors=True,
        protected_contracts=True,
    )
    request = PreparedRequest(
        key="listItems",
        method="GET",
        path="/v3/items",
        query={},
        body=None,
        is_write=False,
    )
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_SENSITIVE"):
        transport.execute(store_code="HK2615", request=request)


def test_protected_report_zip_rejects_nested_zip_credentials() -> None:
    from app.integrations.walmart.https_transport import _zip_contains_sensitive

    nested = b"self-extracting-prefix" + _zip_bytes(b"fake-secret")
    outer = _zip_bytes(nested)

    assert _zip_contains_sensitive(outer, ("fake-secret",))


def test_protected_report_zip_rejects_inconsistent_central_directory_count() -> None:
    from app.integrations.walmart.https_transport import (
        TransportRejected,
        _zip_contains_sensitive,
    )

    payload = bytearray(_zip_bytes(b"synthetic"))
    eocd = payload.rfind(bytes([80, 75, 5, 6]))
    assert eocd >= 0
    payload[eocd + 8 : eocd + 12] = bytes(4)

    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_INVALID"):
        _zip_contains_sensitive(bytes(payload), ("synthetic-secret",))


def _zip64_empty_archive() -> bytes:
    import struct

    eocd_sig = bytes((80, 75, 6, 6))
    locator_sig = bytes((80, 75, 6, 7))
    classic_sig = bytes((80, 75, 5, 6))
    record = struct.pack("<4sQ2H2I4Q", eocd_sig, 44, 45, 45, 0, 0, 0, 0, 0, 0)
    locator = struct.pack("<4sIQI", locator_sig, 0, 0, 1)
    eocd = struct.pack("<4s4H2IH", classic_sig, 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    return record + locator + eocd


def _zip64_wrap_classic(archive: bytes, *, prefix: bytes = b"") -> bytes:
    import struct

    eocd_sig = bytes((80, 75, 5, 6))
    eocd_offset = archive.rfind(eocd_sig)
    assert eocd_offset >= 0
    _, _, disk_entries, total_entries = struct.unpack_from("<4H", archive, eocd_offset + 4)
    directory_size, directory_offset = struct.unpack_from("<II", archive, eocd_offset + 12)
    record = struct.pack(
        "<4sQ2H2I4Q",
        bytes((80, 75, 6, 6)),
        44,
        45,
        45,
        0,
        0,
        disk_entries,
        total_entries,
        directory_size,
        directory_offset,
    )
    locator = struct.pack("<4sIQI", bytes((80, 75, 6, 7)), 0, eocd_offset, 1)
    classic_eocd = bytearray(archive[eocd_offset:])
    struct.pack_into("<4H2I", classic_eocd, 4, 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    return prefix + archive[:eocd_offset] + record + locator + classic_eocd


def test_protected_report_zip_accepts_nonempty_zip64_with_sfx_prefixes() -> None:
    from app.integrations.walmart.https_transport import _zip_contains_sensitive

    classic = _zip_bytes(b"synthetic")
    for prefix in (b"", b"self-extracting-prefix"):
        archive = _zip64_wrap_classic(classic, prefix=prefix)
        assert _zip_contains_sensitive(archive, ("synthetic-secret",)) is False


def test_protected_report_zip_accepts_empty_zip64_with_sfx_prefix() -> None:
    from app.integrations.walmart.https_transport import _zip_contains_sensitive

    archive = _zip64_empty_archive()
    assert _zip_contains_sensitive(archive, ("synthetic-secret",)) is False
    assert (
        _zip_contains_sensitive(b"self-extracting-prefix" + archive, ("synthetic-secret",)) is False
    )


def test_protected_report_zip_rejects_zip64_count_mismatch() -> None:
    from app.integrations.walmart.https_transport import (
        TransportRejected,
        _zip_contains_sensitive,
    )

    payload = bytearray(_zip64_empty_archive())
    payload[24:40] = (1).to_bytes(8, "little") + (1).to_bytes(8, "little")

    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_INVALID"):
        _zip_contains_sensitive(bytes(payload), ("synthetic-secret",))


def test_protected_report_zip_entry_count_is_preflighted() -> None:
    import io

    from app.integrations.walmart.https_transport import (
        MAX_ZIP_ENTRIES_SCAN,
        TransportRejected,
        _zip_contains_sensitive,
    )

    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_STORED) as archive:
        for index in range(MAX_ZIP_ENTRIES_SCAN + 1):
            archive.writestr(f"{index}.txt", b"x")

    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_TOO_LARGE"):
        _zip_contains_sensitive(payload.getvalue(), ("synthetic-secret",))


def test_protected_report_zip_rejects_credential_values_before_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    class EchoZipClient(FakeClient):
        def stream(self, method: str, url: str, **kwargs: Any) -> FakeStream:
            self.calls.append((method, url, kwargs))
            if url.endswith("/v3/token"):
                return FakeStream(200, b'{"access_token":"synthetic-token"}')
            if url.endswith("/v3/reports/downloadReport"):
                return FakeStream(
                    200,
                    json.dumps(
                        {
                            "requestId": "synthetic-report",
                            "downloadURL": "https://marketplace.walmartapis.com/v3/reports/synthetic",
                        }
                    ).encode(),
                )
            if url.endswith("/v3/reports/synthetic"):
                return FakeStream(200, _zip_bytes(b"fake-secret"))
            pytest.fail("unexpected provider request")

    FakeClient.instances.clear()
    monkeypatch.setattr(httpx, "Client", EchoZipClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
        protected_contracts=True,
    )
    request = PreparedRequest(
        key="report_download",
        method="GET",
        path="/v3/reports/downloadReport",
        query={"requestId": "synthetic-report"},
        body=None,
        is_write=False,
        response_kind="zip",
    )
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_SENSITIVE"):
        transport.execute(store_code="HK2615", request=request)


@pytest.mark.parametrize(
    "url",
    [
        "http://43.135.153.225:3128",
        "https://10.2.3.4:3128",
        "http://localhost:3128",
        "http://127.0.0.1:3128",
        "http://user:password@10.1.2.3:3128",
        "http://10.1.2.3:3128/path",
    ],
)
def test_unsafe_proxy_rejected(url: str) -> None:
    with pytest.raises(TransportRejected, match="WALMART_PRIVATE_EGRESS_REQUIRED"):
        WalmartHttpsTransport(
            proxy_by_store={"HK2615": url},
            secret_resolver=FakeSecretResolver(),
        )


def test_no_arbitrary_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeClient.instances.clear()
    monkeypatch.setattr(httpx, "Client", FakeClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.2.3.4:3128"},
        secret_resolver=FakeSecretResolver(),
    )
    req = PreparedRequest(
        key="bad",
        method="GET",
        path="//localhost/private",
        query={},
        body=None,
        is_write=False,
    )
    with pytest.raises(TransportRejected, match="WALMART_OPERATION_INVALID"):
        transport.execute(store_code="HK2615", request=req)
    assert FakeClient.instances == []


def test_credentials_repr_is_redacted() -> None:
    assert "fake-secret" not in repr(
        ClientCredentials(client_id="fake-id", client_secret="fake-secret")
    )


def test_oversize_provider_response_rejected_before_json(monkeypatch: pytest.MonkeyPatch) -> None:
    class OversizeClient(FakeClient):
        def stream(self, method: str, url: str, **kwargs: Any) -> FakeStream:
            self.calls.append((method, url, kwargs))
            if url.endswith("/v3/token"):
                return FakeStream(200, b'{"access_token":"synthetic-token"}')
            return FakeStream(200, b"x" * (1024 * 1024 + 1))

    monkeypatch.setattr(httpx, "Client", OversizeClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
    )
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_TOO_LARGE"):
        transport.execute(store_code="HK2615", request=fake_request())


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
def test_protected_contract_transport_methods_and_empty_success(monkeypatch, method):
    class NoContentClient(FakeClient):
        def stream(self, method, url, **kwargs):
            if url.endswith("/v3/token"):
                return FakeStream(200, b'{"access_token":"synthetic-token"}')
            assert method in ("GET", "POST", "PUT", "PATCH", "DELETE")
            return FakeStream(204, b"")

    monkeypatch.setattr(httpx, "Client", NoContentClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
        protected_contracts=True,
    )
    request = PreparedRequest(
        key="synthetic_contract",
        method=method,
        path="/v3/example",
        query={},
        body=None,
        is_write=method != "GET",
    )
    assert transport.execute(store_code="HK2615", request=request) == (204, None)


def test_protected_report_zip_same_origin_no_token(monkeypatch):
    import json

    class ZipClient(FakeClient):
        def stream(self, method, url, **kwargs):
            if url.endswith("/v3/token"):
                assert kwargs["timeout"] == 12.0
                return FakeStream(200, b'{"access_token":"synthetic-token"}')
            if url.endswith("/v3/reports/downloadReport"):
                assert self.kwargs["timeout"] == 90.0
                return FakeStream(
                    200,
                    json.dumps(
                        {
                            "requestId": "synthetic-report",
                            "downloadURL": "https://marketplace.walmartapis.com/v3/reports/synthetic",
                        }
                    ).encode(),
                )
            assert url == "https://marketplace.walmartapis.com/v3/reports/synthetic"
            assert "WM_SEC.ACCESS_TOKEN" not in kwargs["headers"]
            assert kwargs["timeout"] == 30.0
            return FakeStream(200, _zip_bytes(b"synthetic"))

    monkeypatch.setattr(httpx, "Client", ZipClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
        timeout=90.0,
        protected_contracts=True,
    )
    status, result = transport.execute(
        store_code="HK2615",
        request=PreparedRequest(
            key="report_download",
            method="GET",
            path="/v3/reports/downloadReport",
            query={"requestId": "synthetic-report"},
            body=None,
            is_write=False,
            response_kind="zip",
        ),
    )
    assert status == 200 and result["request_id"] == "synthetic-report"


@pytest.mark.parametrize(
    "embedded_secret",
    [
        "synthetic-token",
        "fake-id",
        "fake-secret",
        "fake%2Dsecret",
    ],
)
def test_protected_report_zip_rejects_credentials_in_download_url_before_get(
    monkeypatch: pytest.MonkeyPatch, embedded_secret: str
) -> None:
    import json

    class LeakedCredentialClient(FakeClient):
        def stream(self, method: str, url: str, **kwargs: Any) -> FakeStream:
            self.calls.append((method, url, kwargs))
            if url.endswith("/v3/token"):
                return FakeStream(200, b'{"access_token":"synthetic-token"}')
            if url.endswith("/v3/reports/downloadReport"):
                payload = {
                    "requestId": "synthetic-report",
                    "downloadURL": (
                        "https://marketplace.walmartapis.com/v3/reports/synthetic"
                        f"?opaque={embedded_secret}"
                    ),
                }
                return FakeStream(200, json.dumps(payload).encode())
            pytest.fail("credential-bearing download URL reached HTTP client")

    LeakedCredentialClient.instances.clear()
    monkeypatch.setattr(httpx, "Client", LeakedCredentialClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
        protected_contracts=True,
    )
    request = PreparedRequest(
        key="report_download",
        method="GET",
        path="/v3/reports/downloadReport",
        query={"requestId": "synthetic-report"},
        body=None,
        is_write=False,
        response_kind="zip",
    )
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_SENSITIVE"):
        transport.execute(store_code="HK2615", request=request)
    client = LeakedCredentialClient.instances[0]
    assert len(client.calls) == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://example.invalid/v3/file",
        "https://marketplace.walmartapis.com:444/v3/file",
        "https://user@marketplace.walmartapis.com/v3/file",
        "https://marketplace.walmartapis.com/v3/%2e%2e/file",
    ],
)
def test_protected_report_zip_refuses_unapproved_origin(url):
    from app.integrations.walmart.https_transport import _fetch_protected_report_zip

    class NoDownload:
        def stream(self, *args, **kwargs):
            pytest.fail("unsafe URL reached transport")

    with pytest.raises(TransportRejected, match="WALMART_REPORT_DOWNLOAD_HOST_DENIED"):
        _fetch_protected_report_zip(NoDownload(), 200, {"downloadURL": url})


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
def test_explicit_protected_vpc_transport_uses_only_bound_store_and_fixed_host(monkeypatch, method):
    FakeClient.instances.clear()
    monkeypatch.setattr(httpx, "Client", FakeClient)
    transport = WalmartHttpsTransport(
        proxy_by_store={},
        direct_bound_store="HK2615",
        secret_resolver=FakeSecretResolver(),
        protected_contracts=True,
    )
    request = PreparedRequest(
        key="synthetic_contract",
        method=method,
        path="/v3/example",
        query={},
        body=None,
        is_write=method != "GET",
    )
    with pytest.raises(TransportRejected, match="WALMART_STORE_NOT_AUTHORIZED"):
        transport.execute(store_code="CN2502", request=request)
    assert not FakeClient.instances
    assert transport.execute(store_code="HK2615", request=request) == (200, {"items": []})
    client = FakeClient.instances[0]
    assert client.kwargs["proxy"] is None
    assert client.kwargs["trust_env"] is False
    assert client.kwargs["follow_redirects"] is False
    assert [call[:2] for call in client.calls] == [
        ("POST", "https://marketplace.walmartapis.com/v3/token"),
        (method, "https://marketplace.walmartapis.com/v3/example"),
    ]


def test_protected_direct_transport_rejects_ambiguous_configuration():
    with pytest.raises(TransportRejected, match="WALMART_DIRECT_EGRESS_NOT_APPROVED"):
        WalmartHttpsTransport(
            proxy_by_store={},
            direct_bound_store="HK2615",
            secret_resolver=FakeSecretResolver(),
        )
    with pytest.raises(TransportRejected, match="WALMART_DIRECT_EGRESS_NOT_APPROVED"):
        WalmartHttpsTransport(
            proxy_by_store={"HK2615": "http://10.2.3.4:3128"},
            direct_bound_store="HK2615",
            secret_resolver=FakeSecretResolver(),
            protected_contracts=True,
        )


def test_nested_report_limits_and_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.integrations.walmart import https_transport as transport

    scan = transport._zip_contains_sensitive
    secrets = ("fake-secret",)
    assert scan(_zip_bytes(_zip_bytes(b"fake-secret")), secrets)
    inner = _zip_bytes(b"clean")
    assert not scan(_zip_bytes(inner), secrets)
    with pytest.raises(TransportRejected, match="TOO_LARGE"):
        scan(_zip_bytes(_zip_bytes(_zip_bytes(_zip_bytes(inner)))), secrets)
    monkeypatch.setattr(transport, "MAX_ZIP_UNCOMPRESSED_SCAN_BYTES", len(inner) + 4)
    with pytest.raises(TransportRejected, match="TOO_LARGE"):
        scan(_zip_bytes(inner), secrets)


def test_packaged_rate_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "Client", FakeClient)
    monkeypatch.setattr(
        FakeStream,
        "headers",
        {
            "X-Current-Token-Count": "4",
            "Retry-After": "7",
            "Set-Cookie": "private",
            "X-Next-Replenishment-Time": "fake-secret",
        },
        raising=False,
    )
    transport = WalmartHttpsTransport(
        proxy_by_store={"HK2615": "http://10.3.4.5:3128"},
        secret_resolver=FakeSecretResolver(),
        protected_contracts=True,
    )
    status, _, headers = transport.execute_with_rate_headers(
        store_code="HK2615", request=fake_request()
    )
    assert status == 200
    assert headers == {"x-current-token-count": "4", "retry-after": "7"}


def test_zip64_requires_valid_record_signature() -> None:
    from app.integrations.walmart.https_transport import _zip_entry_count_before_open

    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_INVALID"):
        _zip_entry_count_before_open(b"xxxx" + _zip64_empty_archive()[4:])
