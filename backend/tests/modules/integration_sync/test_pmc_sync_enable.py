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
    assert catalog.enable_pmc_sync("other") is None  # wrong account: nothing changes
    assert all(not i.outbound_enabled for i, _ in _rows(session))
    assert catalog.enable_pmc_sync("primary") == {
        "interfaces": 8,
        "scheduled_now": 0,
        "kept": 0,
        "schedule_off": 8,
    }
    rows = _rows(session)
    assert len(rows) == 8
    for interface, config in rows:
        assert interface.outbound_enabled is True and config.is_enabled is True
        assert config.schedule_enabled is False and config.next_run_at is None


def test_step_one_switches_off_a_schedule_left_from_before(session):
    """#431 终审 P1：以前设过定时、只是接口关着的，第一步打开接口时定时必须关掉，不能自动跑。"""
    catalog = _bootstrap(session)
    for _, config in _rows(session):
        config.schedule_enabled = True
        config.schedule_cron = "0 4,16 * * *"
        config.next_run_at = datetime(2026, 12, 13, 4, 0, tzinfo=UTC)
    session.commit()
    assert catalog.enable_pmc_sync("primary")["schedule_off"] == 8
    for interface, config in _rows(session):
        assert interface.outbound_enabled is True
        assert config.schedule_enabled is False and config.next_run_at is None


def test_schedule_is_a_separate_step_and_keeps_a_cron_already_running(session):
    catalog = _bootstrap(session)
    assert catalog.enable_pmc_sync("primary") is not None
    # Between the two steps one interface was scheduled by hand in the task centre: keep it.
    kept = next(c for i, c in _rows(session) if i.interface_key == "purchasePlanList")
    kept.schedule_enabled, kept.schedule_cron = True, "10 2 * * *"
    session.commit()
    counts = catalog.enable_pmc_sync("primary", schedule=True)
    assert counts == {"interfaces": 8, "scheduled_now": 7, "kept": 1, "schedule_off": 0}
    now = datetime.now(UTC)
    for interface, config in _rows(session):
        assert config.schedule_enabled is True
        if interface.interface_key == "purchasePlanList":
            assert config.schedule_cron == "10 2 * * *"
        else:
            assert config.schedule_timezone == "UTC"
            assert config.schedule_cron == PMC_SYNC_SCHEDULE_CRONS[interface.interface_key]
            planned = config.next_run_at
            assert planned is not None
            planned = planned if planned.tzinfo else planned.replace(tzinfo=UTC)
            assert planned > now


def test_re_running_the_bootstraps_keeps_what_was_turned_on(session):
    """#431 终审 P2：以后重跑 PMC 登记脚本，不能把已打开的同步关回去。"""
    catalog = _bootstrap(session)
    catalog.enable_pmc_sync("primary", schedule=True)
    before = {
        i.interface_key: (c.schedule_cron, c.next_run_at, c.page_size) for i, c in _rows(session)
    }
    domestic = catalog.bootstrap_pmc_domestic_governance("primary")
    purchase = catalog.bootstrap_pmc_purchase_governance("primary")
    assert set(domestic.interface_statuses) == set(purchase.interface_statuses) == {"unchanged"}
    for interface, config in _rows(session):
        assert interface.outbound_enabled is True
        assert config.is_enabled is True and config.schedule_enabled is True
        key = interface.interface_key
        assert (config.schedule_cron, config.next_run_at, config.page_size) == before[key]


def test_re_running_the_bootstraps_still_repairs_catalog_fields(session):
    catalog = _bootstrap(session)
    catalog.enable_pmc_sync("primary")
    interface = next(i for i, _ in _rows(session) if i.interface_key == "purchaseOrderList")
    good = interface.endpoint_path
    interface.endpoint_path = "/drifted"
    session.commit()
    result = catalog.bootstrap_pmc_purchase_governance("primary")
    assert result.interface_statuses.count("updated") == 1
    session.refresh(interface)
    assert interface.endpoint_path == good and interface.outbound_enabled is True


def test_missing_governance_changes_nothing(session):
    catalog = IntegrationCatalogService(session)
    catalog.bootstrap_pmc_domestic_governance("primary")  # purchase rows never created
    assert catalog.enable_pmc_sync("primary") is None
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
