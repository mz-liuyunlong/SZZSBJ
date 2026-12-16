"""Restricted replay configuration must fail closed; no external services."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.integrations.walmart import scf_runtime as runtime
from app.integrations.walmart.contracts import ContractError


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_REPLAY_CACHE", {})
    monkeypatch.setenv(runtime.GENERIC_POLICY_ENV, "restricted-read")
    monkeypatch.delenv(runtime.REPLAY_DIR_ENV, raising=False)
    monkeypatch.delenv(runtime.REPLAY_REDIS_ENV, raising=False)


def test_restricted_conflicting_backends_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(runtime.REPLAY_DIR_ENV, str(tmp_path))
    monkeypatch.setenv(runtime.REPLAY_REDIS_ENV, "redis://example.invalid/0")
    with pytest.raises(ContractError, match="WALMART_REPLAY_CONFIGURATION_INVALID"):
        runtime._replay_store_from_env()
    assert not runtime._REPLAY_CACHE


def test_restricted_config_change_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(runtime.REPLAY_DIR_ENV, str(tmp_path))
    first = runtime._replay_store_from_env()
    assert runtime._replay_store_from_env() is first
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv(runtime.REPLAY_DIR_ENV, str(other))
    with pytest.raises(ContractError, match="WALMART_REPLAY_CONFIGURATION_CHANGED"):
        runtime._replay_store_from_env()
    assert len(runtime._REPLAY_CACHE) == 1


def test_restricted_cache_not_shared_with_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(runtime.REPLAY_DIR_ENV, str(tmp_path))
    monkeypatch.setenv(runtime.GENERIC_POLICY_ENV, "legacy")
    monkeypatch.setenv("SZZSBJ_WALMART_CLOUD_SECURITY_MODE", "legacy")
    legacy = runtime._replay_store_from_env()
    monkeypatch.setenv(runtime.GENERIC_POLICY_ENV, "restricted-read")
    assert runtime._replay_store_from_env() is not legacy


def test_legacy_conflicting_config_retains_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(runtime.GENERIC_POLICY_ENV, "legacy")
    monkeypatch.setenv(runtime.REPLAY_DIR_ENV, str(tmp_path))
    monkeypatch.setenv(runtime.REPLAY_REDIS_ENV, "redis://example.invalid/0")
    monkeypatch.delenv("SZZSBJ_WALMART_CLOUD_SECURITY_MODE", raising=False)
    with pytest.raises(ContractError, match="WALMART_REPLAY_CONFIGURATION_INVALID"):
        runtime._replay_store_from_env()
    monkeypatch.setenv("SZZSBJ_WALMART_CLOUD_SECURITY_MODE", "legacy")
    assert runtime._replay_store_from_env().shared
