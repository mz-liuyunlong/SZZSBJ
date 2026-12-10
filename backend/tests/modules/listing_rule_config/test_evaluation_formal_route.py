"""Formal target selection is deterministic and never connects to a database."""

from pydantic import SecretStr
from sqlalchemy import make_url

from app.core.config import AppEnvironment, Settings
from app.modules.listing_rule_config.evaluation_publication import (
    is_formal_evaluation_bind,
    select_evaluation_route,
)

PROD = make_url("postgresql+psycopg://test:test@db.internal:5432/szzsbj_app")
FIXTURE = make_url("postgresql+psycopg://test:test@127.0.0.1:5432/listing_evaluation_test_ci")


def settings(env=AppEnvironment.PRODUCTION, **overrides):
    values = {
        "app_env": env,
        "database_url": SecretStr(PROD.render_as_string(hide_password=False)),
        "test_database_url": SecretStr(FIXTURE.render_as_string(hide_password=False)),
    }
    return Settings.model_construct(**(values | overrides))


def test_existing_default_flags_enable_formal_route():
    cfg = settings()
    assert is_formal_evaluation_bind(PROD, cfg)
    assert select_evaluation_route(PROD, cfg)


def test_local_production_tunnel_never_selects_new_writer():
    cfg = settings(AppEnvironment.LOCAL)
    assert not select_evaluation_route(PROD.set(host="127.0.0.1", port=55432), cfg)
    assert not is_formal_evaluation_bind(PROD, cfg)


def test_named_test_target_uses_same_route():
    assert select_evaluation_route(FIXTURE, settings(AppEnvironment.TEST))


def test_wrong_production_binding_fails_closed():
    import pytest

    with pytest.raises(RuntimeError, match="TARGET_BLOCKED"):
        select_evaluation_route(PROD.set(host="other-db"), settings())


def test_disabled_existing_flag_does_not_fall_back_in_production():
    import pytest

    with pytest.raises(RuntimeError, match="TARGET_BLOCKED"):
        select_evaluation_route(PROD, settings(listing_evaluation_publish_enabled=False))
