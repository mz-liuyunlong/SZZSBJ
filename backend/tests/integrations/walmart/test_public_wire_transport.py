"""Public profile codec and direct HTTP tests with synthetic provider responses."""

from __future__ import annotations

import base64
import json
from dataclasses import replace

import httpx
import pytest

from app.integrations.walmart.contracts import ContractError, ContractRegistry, Field, Operation
from app.integrations.walmart.https_transport import (
    ClientCredentials,
    TransportRejected,
    WalmartHttpsTransport,
)

STORE = "HK2614"


def registry(method="GET", media="application/json", schema=None, kind="json", **wire):
    profile = {
        "response_media": ["application/json"],
        "max_request_bytes": 100000,
        "max_response_bytes": 100000,
        "rate_rules": [{"group": "synthetic", "limit": 2, "window_ms": 60000}],
        **wire,
    }
    return ContractRegistry(
        (
            Operation(
                key="synthetic_public",
                method=method,
                path="/v4/synthetic/{id}",
                fields=(
                    Field("id", "path", required=True),
                    Field("WM_GLOBAL_VERSION", "header", required=True),
                ),
                has_body=schema is not None,
                body_required=schema is not None,
                request_schema=schema,
                request_content_type=media,
                response_kind=kind,
                source="synthetic-test",
                enabled=True,
                family="test",
                permission="action:walmart:test:write",
                wire=profile,
            ),
        )
    )


def prepare(reg, body=None):
    return reg.prepare(
        "synthetic_public",
        params={"id": "123", "WM_GLOBAL_VERSION": "3.1"},
        body=body,
        allow_writes=True,
    )


class Secrets:
    def get_store_credentials(self, store_code):
        assert store_code == STORE
        return ClientCredentials("synthetic-client", "synthetic-secret")


def transport(monkeypatch, media, data, *, status=200):
    sent = []
    real_client = httpx.Client

    def handler(req):
        sent.append(req)
        if req.url.path == "/v3/token":
            return httpx.Response(200, json={"access_token": "synthetic-bearer"})
        return httpx.Response(
            status,
            content=data,
            headers={"content-type": media, "x-current-token-count": "1"},
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    )
    return (
        WalmartHttpsTransport(
            proxy_by_store={},
            secret_resolver=Secrets(),
            direct_bound_store=STORE,
            protected_contracts=True,
        ),
        sent,
    )


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
def test_all_methods_fixed_host_and_dynamic_header(monkeypatch, method):
    http, sent = transport(monkeypatch, "application/json", b'{"ok":true}')
    req = prepare(registry(method))
    status, result = http.execute(store_code=STORE, request=req)
    assert status == 200
    assert result.data == {"ok": True}
    assert result.headers["x-current-token-count"] == "1"
    assert sent[-1].url.host == "marketplace.walmartapis.com"
    assert sent[-1].url.path == "/v4/synthetic/123"
    assert sent[-1].method == method
    assert sent[-1].headers["wm_global_version"] == "3.1"
    assert sent[-1].headers["wm_sec.access_token"] == "synthetic-bearer"


@pytest.mark.parametrize(
    ("media", "schema", "body", "expected"),
    [
        ("application/xml", {"type": "string"}, "<a>\nhello</a>", b"<a>\nhello</a>"),
        (
            "application/x-www-form-urlencoded",
            {"type": "object"},
            {"a": "hello world"},
            b"a=hello+world",
        ),
        ("application/json", {"type": "object"}, {"b": 2, "a": 1}, b'{"a":1,"b":2}'),
    ],
)
def test_request_media(monkeypatch, media, schema, body, expected):
    http, sent = transport(monkeypatch, "application/json", b"{}")
    http.execute(store_code=STORE, request=prepare(registry("POST", media, schema), body))
    assert sent[-1].headers["content-type"] == media
    assert sent[-1].content == expected


def test_multipart_bytes_not_a_path(monkeypatch):
    http, sent = transport(monkeypatch, "application/json", b"{}")
    schema = {
        "type": "object",
        "properties": {"file": {"type": "string", "format": "binary"}},
        "required": ["file"],
        "additionalProperties": False,
    }
    reg = registry("POST", "multipart/form-data", schema)
    payload = {
        "file": {
            "filename": "feed.json",
            "content_type": "application/json",
            "data_base64": base64.b64encode(b'{"sku":"example"}').decode(),
        }
    }
    http.execute(store_code=STORE, request=prepare(reg, payload))
    assert sent[-1].headers["content-type"].startswith("multipart/form-data; boundary=")
    assert b'filename="feed.json"' in sent[-1].content
    assert b'{"sku":"example"}' in sent[-1].content
    payload["file"]["filename"] = "../secret"
    with pytest.raises(ContractError, match="WALMART_FILE_INVALID"):
        prepare(reg, payload)


@pytest.mark.parametrize(
    ("kind", "media", "body", "expected"),
    [
        ("xml", "application/xml", b"<items/>", "<items/>"),
        ("text", "text/csv", b"sku,qty\nA,1", "sku,qty\nA,1"),
        ("file", "application/octet-stream", b"file-bytes", b"file-bytes"),
    ],
)
def test_response_media(monkeypatch, kind, media, body, expected):
    http, _ = transport(monkeypatch, media, body)
    _, result = http.execute(
        store_code=STORE, request=prepare(registry(kind=kind, response_media=[media]))
    )
    if kind == "file":
        assert base64.b64decode(result.data["data_base64"]) == expected
    else:
        assert result.data == expected


def test_response_media_mismatch(monkeypatch):
    http, _ = transport(monkeypatch, "text/html", b"<html/>")
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_MEDIA_MISMATCH"):
        http.execute(store_code=STORE, request=prepare(registry()))


def test_429_preserves_provider_quota_despite_large_body(monkeypatch):
    http, sent = transport(monkeypatch, "text/html", b"x" * (1024 * 1024), status=429)
    code, result = http.execute(store_code=STORE, request=prepare(registry()))
    assert code == 429
    assert result.headers["x-current-token-count"] == "1"
    assert result.data == {"code": "WALMART_HTTP_429"}
    assert len(sent) == 2


def test_presigned_download_stays_same_origin_and_uses_no_bearer(monkeypatch):
    calls = []
    original_client = httpx.Client

    def handler(req):
        calls.append(req)
        if req.url.path == "/v3/token":
            return httpx.Response(200, json={"access_token": "synthetic-bearer"})
        if req.url.path == "/v4/synthetic/123":
            assert req.headers["accept"] == "application/json"
            return httpx.Response(
                200,
                json={"downloadURL": "https://marketplace.walmartapis.com/v3/files/abc?sig=fake"},
            )
        assert req.url.path == "/v3/files/abc"
        assert "wm_sec.access_token" not in req.headers
        assert "authorization" not in req.headers
        assert req.headers["accept"] == "application/octet-stream"
        return httpx.Response(
            200, content=b"file", headers={"content-type": "application/octet-stream"}
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original_client(transport=httpx.MockTransport(handler), **kw)
    )
    http = WalmartHttpsTransport(
        proxy_by_store={},
        secret_resolver=Secrets(),
        direct_bound_store=STORE,
        protected_contracts=True,
    )
    reg = registry(
        kind="file",
        response_media=["application/octet-stream"],
        download={"url_field": "downloadURL", "path_prefix": "/v3/files/"},
    )
    _, result = http.execute(store_code=STORE, request=prepare(reg))
    assert base64.b64decode(result.data["data_base64"]) == b"file"
    assert len(calls) == 3


@pytest.mark.parametrize(
    ("request_id", "suffix", "error"),
    [
        ("different", "sample", "WALMART_REPORT_REQUEST_MISMATCH"),
        ("expected", "synthetic-bearer", "WALMART_RESPONSE_SENSITIVE"),
        ("expected", "synthetic%2Dsecret", "WALMART_RESPONSE_SENSITIVE"),
    ],
)
def test_download_checks_metadata_before_fetch(monkeypatch, request_id, suffix, error):
    link = {
        "requestId": request_id,
        "downloadURL": "https://marketplace.walmartapis.com/v3/files/abc?sig=" + suffix,
    }
    http, sent = transport(monkeypatch, "application/json", json.dumps(link).encode())
    op = registry(
        kind="file",
        response_media=["application/octet-stream"],
        download={"url_field": "downloadURL", "path_prefix": "/v3/files/"},
    ).get("synthetic_public")
    reg = ContractRegistry(
        (replace(op, fields=(*op.fields, Field("requestId", "query", required=True))),)
    )
    req = reg.prepare(
        op.key, params={"id": "123", "WM_GLOBAL_VERSION": "3.1", "requestId": "expected"}
    )
    with pytest.raises(TransportRejected, match=error):
        http.execute(store_code=STORE, request=req)
    assert [request.url.path for request in sent] == ["/v3/token", "/v4/synthetic/123"]


@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize(
    "body",
    [
        rb'{"items":[{"note":"prefix synthetic\u002dbearer suffix"}]}',
        rb'{"synthetic\u002dsecret":"redacted"}',
        '{"message":"synthetic-client"}'.encode("utf-16"),
    ],
)
def test_decoded_json_rejects_credential_values(monkeypatch, status, body):
    http, sent = transport(monkeypatch, "application/json", body, status=status)
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_SENSITIVE"):
        http.execute(store_code=STORE, request=prepare(registry()))
    assert len(sent) == 2


@pytest.mark.parametrize("status", [200, 400])
def test_decoded_json_allows_normal_escaped_values(monkeypatch, status):
    body = rb'{"items":[{"note":"normal\u002dvalue"}]}'
    http, _ = transport(monkeypatch, "application/json", body, status=status)
    code, result = http.execute(store_code=STORE, request=prepare(registry()))
    assert code == status
    assert result.data == {"items": [{"note": "normal-value"}]}


def _report_archive(data):
    import io
    import zipfile

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("report", data)
    return stream.getvalue()


@pytest.mark.parametrize(
    "kind,media", [("zip", "application/zip"), ("file", "application/octet-stream")]
)
@pytest.mark.parametrize("case", ["clean", "sensitive", "oversized"])
def test_public_archive_checks_before_encoding(monkeypatch, kind, media, case):
    from app.integrations.walmart import https_transport

    inner = _report_archive(b"synthetic-secret" if case == "sensitive" else b"product")
    payload = _report_archive(inner)
    http, _ = transport(monkeypatch, media, payload)
    request = prepare(registry(kind=kind, response_media=[media]))
    if case == "clean":
        _, result = http.execute(store_code=STORE, request=request)
        assert base64.b64decode(result.data["data_base64"]) == payload
        return
    if case == "oversized":
        monkeypatch.setattr(https_transport, "MAX_ZIP_UNCOMPRESSED_SCAN_BYTES", len(inner))
    reason = "SENSITIVE" if case == "sensitive" else "TOO_LARGE"
    with pytest.raises(TransportRejected, match="WALMART_RESPONSE_" + reason):
        http.execute(store_code=STORE, request=request)


def test_approved_basic_auth_stays_in_transport(monkeypatch):
    from app.integrations.walmart.public_catalog import reviewed_public_operations

    reg = ContractRegistry(reviewed_public_operations())
    expected = base64.b64encode(b"synthetic-client:synthetic-secret").decode()
    assert {op.key for op in reviewed_public_operations() if op.wire.get("provider_basic")} == {
        "wfs_quantity_recommendations",
        "simplified_shipping_get",
        "simplified_shipping_create",
        "simplified_shipping_update",
        "simplified_shipping_fc_update",
        "feed_submit_program_actions",
    }
    request = reg.prepare(
        "wfs_quantity_recommendations",
        params={"WM_GLOBAL_VERSION": "3.1"},
        body={"listOfGtins": ["123"]},
        allow_writes=True,
    )
    assert "authorization" not in request.headers
    http, sent = transport(monkeypatch, "application/json", b"{}")
    http.execute(store_code=STORE, request=request)
    assert sent[-1].headers["authorization"] == "Basic " + expected
    assert sent[-1].headers["wm_sec.access_token"] == "synthetic-bearer"
    http.execute(store_code=STORE, request=reg.prepare("departments_list"))
    assert "authorization" not in sent[-1].headers
    monkeypatch.undo()
    http, _ = transport(monkeypatch, "application/json", json.dumps({"echo": expected}).encode())
    with pytest.raises(TransportRejected, match="RESPONSE_SENSITIVE"):
        http.execute(store_code=STORE, request=request)


@pytest.mark.parametrize("status", [200, 202])
def test_shipment_label_file_or_pending(monkeypatch, status):
    from app.integrations.walmart.marketplace_extensions import marketplace_extensions
    from app.integrations.walmart.scf_bridge import _decode_public_result

    reg = ContractRegistry(marketplace_extensions())
    req = reg.prepare(
        "inbound_label_download",
        params={
            "WM_GLOBAL_VERSION": "3.1",
            "shipmentId": "test",
            "labelType": "Parcel",
            "labelSize": "X4_6",
        },
    )
    media, data = (
        ("application/pdf", b"%PDF-1.7 test")
        if status == 200
        else ("application/json", b'{"processing":true}')
    )
    http, sent = transport(monkeypatch, media, data, status=status)
    code, result = http.execute(store_code=STORE, request=req)
    assert "application/pdf" in sent[-1].headers["accept"]
    decoded = _decode_public_result(
        {"data": result.data, "content_type": result.content_type, "verification_required": False},
        code=code,
        request=req,
    )
    assert decoded.status_code == status
    if status == 202:
        assert decoded.data is None
        assert decoded.file_bytes is None
    else:
        assert decoded.file_bytes == data


def test_quote_and_reconciliation_headers(monkeypatch):
    from app.integrations.walmart.unified_api import reviewed_registry

    reg = reviewed_registry()
    req = reg.prepare(
        "inbound_shipments_quote_get",
        params={"shipmentId": "sample", "quoteType": "Parcel", "WM_GLOBAL_VERSION": "3.1"},
    )
    with monkeypatch.context() as patch:
        http, sent = transport(patch, "application/json", b"{}")
        http.execute(store_code=STORE, request=req)
        assert sent[-1].headers["wm_global_version"] == "3.1"
        assert sent[-1].headers["wm_market"] == "US"
        assert dict(sent[-1].url.params) == {"shipmentId": "sample", "quoteType": "Parcel"}
    req = reg.prepare(
        "wfs_inventory_reconciliation_download",
        params={"monthYear": "12-2026", "WM_GLOBAL_VERSION": "3.1"},
    )
    http, sent = transport(monkeypatch, "application/octet-stream", b"synthetic")
    http.execute(store_code=STORE, request=req)
    assert sent[-1].headers["wm_market"] == "us"
