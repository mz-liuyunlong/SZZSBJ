from types import SimpleNamespace

import pytest


@pytest.fixture
def pmc_creation_test_settings(monkeypatch):
    """Exercise the real creation gate in test mode without global settings or a database."""
    from app.core.config import AppEnvironment
    from app.modules.pmc_wfs import creation_config

    settings = SimpleNamespace(app_env=AppEnvironment.TEST)
    monkeypatch.setattr(creation_config, "get_settings", lambda: settings)
