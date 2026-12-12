"""开启 PMC 国内仓 / 采购同步（Rocky 2026-12-12）：先只开手动，再单独开每天 2 次的定时。"""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.modules.integration_sync.catalog import (
    PMC_SYNC_SCHEDULE_CRONS,
    IntegrationCatalogService,
)
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    RawRetentionPolicy,
)
from app.modules.integration_sync.pmc_domestic_catalog import PMC_DOMESTIC_SYNC_INTERFACE_SPECS
from app.modules.integration_sync.pmc_purchase_catalog import PMC_PURCHASE_SYNC_INTERFACE_SPECS
from app.modules.integration_sync.scheduler import validate_cron_expression

SPECS = (*PMC_DOMESTIC_SYNC_INTERFACE_SPECS, *PMC_PURCHASE_SYNC_INTERFACE_SPECS)
KEYS = {spec.interface_key for spec in SPECS}


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    try:
        Base.metadata.create_all(
            engine,
            tables=(
                IntegrationInterface.__table__,
                RawRetentionPolicy.__table__,
                IntegrationSyncConfig.__table__,
            ),
        )
        with Session(engine) as s:
            yield s
    finally:
        engine.dispose()


def _bootstrap(session: Session) -> IntegrationCatalogService:
    catalog = IntegrationCatalogService(session)
    catalog.bootstrap_pmc_domestic_governance("primary")
    catalog.bootstrap_pmc_purchase_governance("primary")
    return catalog


def _rows(session: Session):
    return session.execute(
        select(IntegrationInterface, IntegrationSyncConfig)
        .join(IntegrationSyncConfig, IntegrationSyncConfig.interface_id == IntegrationInterface.id)
        .where(IntegrationInterface.interface_key.in_(KEYS))
    ).all()


def test_schedule_table_covers_exactly_the_eight_interfaces_with_valid_staggered_crons():
    assert set(PMC_SYNC_SCHEDULE_CRONS) == KEYS and len(KEYS) == 8
    minutes = set()
    for cron in PMC_SYNC_SCHEDULE_CRONS.values():
        validate_cron_expression(cron)
        minute, hours = cron.split()[:2]
        assert len(hours.split(",")) == 2  # twice a day: low frequency
        assert minute not in {"0", "5", "15", "25", "45"}  # other Lingxing syncs' minutes
        minutes.add((minute, hours))
    assert len(minutes) == 8  # no two PMC syncs start together


def test_enable_opens_manual_runs_only(session):
    catalog = _bootstrap(session)
    assert catalog.enable_pmc_sync("other") is False  # wrong account: nothing changes
    assert all(not i.outbound_enabled for i, _ in _rows(session))
    assert catalog.enable_pmc_sync("primary") is True
    rows = _rows(session)
    assert len(rows) == 8
    for interface, config in rows:
        assert interface.outbound_enabled is True and config.is_enabled is True
        assert config.schedule_enabled is False and config.next_run_at is None


def test_schedule_is_a_separate_step_and_keeps_a_cron_already_running(session):
    catalog = _bootstrap(session)
    assert catalog.enable_pmc_sync("primary") is True
    # One interface was already scheduled by hand in the task centre: keep its cron.
    kept = next(c for i, c in _rows(session) if i.interface_key == "purchasePlanList")
    kept.schedule_enabled, kept.schedule_cron = True, "10 2 * * *"
    session.commit()
    assert catalog.enable_pmc_sync("primary", schedule=True) is True
    now = datetime.now(UTC)
    for interface, config in _rows(session):
        assert config.schedule_enabled is True and config.schedule_timezone == "UTC"
        if interface.interface_key == "purchasePlanList":
            assert config.schedule_cron == "10 2 * * *"
        else:
            assert config.schedule_cron == PMC_SYNC_SCHEDULE_CRONS[interface.interface_key]
            planned = config.next_run_at
            assert planned is not None
            planned = planned if planned.tzinfo else planned.replace(tzinfo=UTC)
            assert planned > now


def test_missing_governance_changes_nothing(session):
    catalog = IntegrationCatalogService(session)
    catalog.bootstrap_pmc_domestic_governance("primary")  # purchase rows never created
    assert catalog.enable_pmc_sync("primary") is False
    assert all(not i.outbound_enabled for i, _ in _rows(session))


def test_script_refuses_without_written_authorization(monkeypatch, capsys):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "enable_pmc_sync.py"
    spec = importlib.util.spec_from_file_location("enable_pmc_sync", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("PMC_SYNC_ENABLE_AUTHORIZED", raising=False)
    assert module.main() == 2
    assert "PMC_SYNC_ENABLE_REQUIRES_AUTHORIZATION" in capsys.readouterr().out
    monkeypatch.setenv("PMC_SYNC_ENABLE_AUTHORIZED", "true")
    monkeypatch.setenv("PMC_SOURCE_ACCOUNT_REF", " bad ")
    assert module.main() == 2
    assert "PMC_SOURCE_ACCOUNT_REF_REQUIRED" in capsys.readouterr().out
