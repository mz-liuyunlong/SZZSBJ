"""Synthetic public wire tests, without live provider traffic."""

from __future__ import annotations

import base64

import pytest

from app.integrations.walmart import public_wire


def profile(**extra):
    return {
        "response_media": ["application/json"],
        "max_request_bytes": 100000,
        "max_response_bytes": 100000,
        "rate_rules": [{"group": "synthetic", "limit": 2, "window_ms": 60000}],
        **extra,
    }


@pytest.mark.parametrize("path", ["/v1/settings/example", "/v3/items/A", "/v4/fulfillment/a"])
def test_versioned_paths(path):
    assert public_wire.validate_public_path(path) == path


@pytest.mark.parametrize(
    "path", ["/v1/token", "/v4/%2e%2e/x", "https://evil.example/v3/x", "/v3/a%2fb"]
)
def test_forbidden_paths(path):
    with pytest.raises(public_wire.WireRejected):
        public_wire.validate_public_path(path)


@pytest.mark.parametrize(
    "header", ["Host", "Authorization", "WM_SEC.ACCESS_TOKEN", "X-Forwarded-Host"]
)
def test_forbidden_headers(header):
    with pytest.raises(public_wire.WireRejected):
        public_wire.header_name(header)


@pytest.mark.parametrize(
    ("media", "body", "expected"),
    [
        ("application/json", {"b": 2, "a": 1}, b'{"a":1,"b":2}'),
        ("application/xml", "<a>\nhello</a>", b"<a>\nhello</a>"),
        ("application/x-www-form-urlencoded", {"a": "hello world"}, b"a=hello+world"),
        ("text/csv", "a,b\n1,2", b"a,b\n1,2"),
    ],
)
def test_wire_request_media(media, body, expected):
    kwargs, headers = public_wire.encode_body(body, media, 1000)
    assert kwargs["content"] == expected
    assert headers["Content-Type"] == media


def test_multipart_file_bytes_and_limit():
    file = {
        "filename": "feed.json",
        "content_type": "application/json",
        "data_base64": base64.b64encode(b'{"sku":"example"}').decode(),
    }
    kwargs, headers = public_wire.encode_body({"file": file}, "multipart/form-data", 2000)
    assert kwargs["files"] == [("file", ("feed.json", b'{"sku":"example"}', "application/json"))]
    assert headers == {}
    with pytest.raises(public_wire.WireRejected):
        public_wire.encode_body({"file": file}, "multipart/form-data", 10)
    with pytest.raises(public_wire.WireRejected):
        public_wire.file_part({**file, "filename": "../secret"})


def test_xml_and_external_download_are_fail_closed():
    with pytest.raises(public_wire.WireRejected, match="WALMART_XML_INVALID"):
        public_wire.safe_xml(b'<!DOCTYPE a [<!ENTITY x "bad">]><a>&x;</a>')
    with pytest.raises(public_wire.WireRejected, match="WALMART_DOWNLOAD_URL_DENIED"):
        public_wire.download_url("https://external.example/v3/files/id", "/v3/files/")


def test_variant_rate_rules_and_size_cap():
    wire = profile(
        rate_rules=[
            {"group": "shared", "limit": 20, "window_ms": 3600000},
            {
                "group": "one-type",
                "limit": 10,
                "window_ms": 3600000,
                "match": {"kind": "A"},
                "max_request_bytes": 100,
            },
        ]
    )
    assert [r["group"] for r in public_wire.selected_rules(wire, {"kind": "A"})] == [
        "one-type",
        "shared",
    ]
    assert public_wire.body_limit(wire, {"kind": "A"}) == 100
    assert public_wire.body_limit(wire, {"kind": "B"}) == 100000


def test_identity_header_binding():
    wire = profile(store_headers={"HK2614": {"wm_partner_id": "synthetic-a"}})
    public_wire.validate_store_headers(wire, {"wm_partner_id": "synthetic-a"}, "HK2614")
    with pytest.raises(public_wire.WireRejected, match="WALMART_HEADER_STORE_MISMATCH"):
        public_wire.validate_store_headers(wire, {"wm_partner_id": "synthetic-a"}, "HK2615")


def test_onboarding_channel_header_requires_store_scope():
    wire = profile(store_headers={"HK2614": {"wm_consumer.channel.type": "synthetic"}})
    public_wire.validate_store_headers(
        wire, {"WM_CONSUMER.CHANNEL.TYPE": "synthetic"}, "HK2614"
    )
    with pytest.raises(public_wire.WireRejected, match="WALMART_HEADER_STORE_MISMATCH"):
        public_wire.validate_store_headers(
            wire, {"WM_CONSUMER.CHANNEL.TYPE": "synthetic"}, "HK2615"
        )


def test_case_insensitive_rate_headers():
    assert public_wire.response_headers(
        profile(), {"X-Current-Token-Count": "0", "Retry-After": "60", "Cookie": "bad"}
    ) == {"x-current-token-count": "0", "retry-after": "60"}
