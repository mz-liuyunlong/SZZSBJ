"""Explicit fixtures shared by module tests. No global settings or database overrides."""

import pytest


@pytest.fixture
def pmc_test_env(monkeypatch):
    """Run simulated creation calls in test mode without touching shared settings."""
    from app.core.config import Settings
    from app.modules.pmc_wfs import creation_config

    settings = Settings(
        APP_ENV="test",
        TEST_DATABASE_URL="postgresql+psycopg://127.0.0.1:1/unused_pmc_test",
    )
    monkeypatch.setattr(creation_config, "get_settings", lambda: settings)
