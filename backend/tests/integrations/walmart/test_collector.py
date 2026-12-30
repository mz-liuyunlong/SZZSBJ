"""V3 response helpers shared by manual and scheduled collection."""

import pytest

from app.integrations.walmart.collector import CollectorError, _sanitize, _total_count


def test_v3_preserves_inventory_count_without_leaking_credentials():
    data = {
        "headers": {"totalCount": "42"},
        "payload": {
            "inventory": [{"sku": "demo", "password": "example", "detail": "Bearer abcdefghijklmn"}]
        },
    }
    safe, hits = _sanitize(data)
    assert hits == 2
    assert safe["payload"]["inventory"] == [
        {"sku": "demo", "password": "[REDACTED]", "detail": "[REDACTED]"}
    ]
    assert _total_count(safe) == 42
    assert data["payload"]["inventory"][0]["password"] == "example"


@pytest.mark.parametrize("value", [True, -1, "bad"])
def test_invalid_count_is_not_empty_success(value):
    with pytest.raises(CollectorError):
        _total_count({"headers": {"totalCount": value}})
