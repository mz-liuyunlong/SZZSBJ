"""SCF runtime setup tests; never invoke SSM or Walmart."""

from __future__ import annotations

import pytest

from app.integrations.walmart.scf_runtime import main_handler


def test_default_runtime_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SZZSBJ_WALMART_LIVE_MODE", raising=False)
    assert main_handler({"operation": "marketplace_call"}, None) == {
        "success": False,
        "status": "WALMART_LIVE_DISABLED",
    }


def test_health_needs_no_credentials() -> None:
    assert main_handler({"operation": "health"}, None)["status"] == ("SAFE_RUNTIME_AVAILABLE")


def test_missing_store_binding_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SZZSBJ_WALMART_LIVE_MODE", "owner-approved-read-only")
    monkeypatch.delenv("SZZSBJ_WALMART_BOUND_STORE", raising=False)
    assert main_handler({}, None)["status"] == "WALMART_STORE_BINDING_MISSING"


@pytest.mark.parametrize("version", [1, 2, 4, None, 3.0, True])
def test_non_v3_denied_before_credentials(monkeypatch, version):
    monkeypatch.setenv("SZZSBJ_WALMART_LIVE_MODE", "owner-approved-read-only")
    monkeypatch.setenv("SZZSBJ_WALMART_BOUND_STORE", "HK9999")
    assert main_handler({"version": version}, None)["status"] == "WALMART_CLOUD_POLICY_REQUIRED"
