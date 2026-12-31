"""Offline tests: no Walmart, Tencent, SSH or database I/O."""

import pytest

from app.integrations.walmart.planner import API_SPECS, STORE_ROUTES, WalmartPlanError, plan_call


def test_routes_and_pending_egress_store() -> None:
    assert len(STORE_ROUTES) == 9
    assert STORE_ROUTES["HK2615"][1] == "43.135.153.225"
    assert STORE_ROUTES["CN2502"][1] is None


def test_colleague_get_catalog() -> None:
    assert len(API_SPECS) == 4
    assert set(API_SPECS) == {
        "wfs_inventory",
        "inbound_shipments",
        "inbound_shipment_items",
        "inventory_log",
    }


def test_authorized_plan() -> None:
    plan = plan_call(
        "HK2615",
        "wfs_inventory",
        {"limit": 20, "offset": 0},
        allowed_stores=frozenset({"HK2615"}),
    )
    assert plan.method == "GET"
    assert plan.path == "/v3/wfs/inventory"
    assert plan.expected_exit_ip == "43.135.153.225"


@pytest.mark.parametrize(
    ("store", "api", "params", "scope", "error"),
    [
        ("CN2502", "wfs_inventory", {}, frozenset({"CN2502"}), "WALMART_EXIT_UNAVAILABLE"),
        ("CN2502", "wfs_inventory", {}, frozenset(), "WALMART_STORE_FORBIDDEN"),
        ("UNKNOWN", "wfs_inventory", {}, frozenset({"UNKNOWN"}), "WALMART_STORE_UNKNOWN"),
        ("HK2615", "wfs_inventory", {}, frozenset(), "WALMART_STORE_FORBIDDEN"),
        ("HK2615", "not_registered", {}, frozenset({"HK2615"}), "WALMART_API_NOT_REGISTERED"),
        (
            "HK2615",
            "wfs_inventory",
            {"url": "https://example.com"},
            frozenset({"HK2615"}),
            "WALMART_PARAM_NOT_ALLOWED",
        ),
        (
            "HK2615",
            "wfs_inventory",
            {"limit": True},
            frozenset({"HK2615"}),
            "WALMART_PARAMS_INVALID",
        ),
        (
            "HK2615",
            "wfs_inventory",
            {"limit": 101},
            frozenset({"HK2615"}),
            "WALMART_PARAMS_INVALID",
        ),
        (
            "HK2615",
            "inbound_shipments",
            {"fromCreateDate": "2026-10-27T00:00:00Z", "toCreateDate": "2026-10-26T00:00:00Z"},
            frozenset({"HK2615"}),
            "WALMART_DATE_RANGE_INVALID",
        ),
    ],
)
def test_fail_closed(
    store: str, api: str, params: dict[str, object], scope: frozenset[str], error: str
) -> None:
    with pytest.raises(WalmartPlanError, match=f"^{error}$"):
        plan_call(store, api, params, allowed_stores=scope)


def test_custom_routes(monkeypatch, tmp_path):
    from app.integrations.walmart.planner import load_routes

    path = tmp_path / "routes.json"
    monkeypatch.setenv("SZZSBJ_WALMART_ROUTES_FILE", str(path))
    path.write_text('{"ZZ0042":["line1","8.8.8.8"]}')
    assert load_routes() == {"ZZ0042": ("line1", "8.8.8.8"), "CN2502": ("", None)}
    for invalid in (
        "{}",
        "[]",
        "invalid",
        '{"CN2502":["r","8.8.8.8"]}',
        '{"ZZ0042":["r","127.0.0.1"]}',
        '{"ZZ0042":["a","8.8.8.8"],"ZZ0042":["b","1.1.1.1"]}',
        '{"ZZ0042":["a","8.8.8.8"],"ZZ0043":["b","8.8.8.8"]}',
        '{"ZZ0042":["a","8.8.8.8"],"ZZ0043":["a","1.1.1.1"]}',
    ):
        path.write_text(invalid)
        with pytest.raises(ValueError, match="WALMART_ROUTES_INVALID"):
            load_routes()
