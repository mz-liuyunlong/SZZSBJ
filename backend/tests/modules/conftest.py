import pytest


@pytest.fixture
def pmc_creation_test_settings(monkeypatch):
    """Production must follow the same permission path with synthetic services and transport."""
    monkeypatch.setenv("APP_ENV", "production")
