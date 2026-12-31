"""「立即拉取」一条龙（终审 P1，导师回复 40）。

合成数据 + 假沃尔玛，不投真 Celery；没配测试库就跳过。

- 定时开：点一次 → 定时跑几轮 → 结算报表和仓储费都到 imported；
- 定时关：点一次建任务；再点不被 409 拒，每点一次推进一步，几次后全部 imported；
- 全部完成后再点 → WFS_REPORT_NOTHING_TO_PULL。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

import tests.modules.wfs_fees.synth as S
from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.integration_sync.catalog import IntegrationCatalogService
from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
    WalmartWfsFeeReportsHandler,
)
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
)
from app.modules.integration_sync.walmart_wfs_fee_catalog import WALMART_WFS_FEE_SYNC_SPEC
from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from app.modules.wfs_fees.report_sync import page, steps
from app.modules.wfs_fees.report_sync.planner import SETTLEMENT, STORAGE
from app.modules.wfs_fees.service import WfsFeeError
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    SETTLEMENT_CSV,
    Clock,
    FakeWalmart,
    _ctx,
    _Result,
    _zip,
)
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    fake_gateway_receipts as fake_gateway_receipts,
)


@pytest.fixture
def session() -> Iterator[Session]:
    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
        transaction.rollback()
    engine.dispose()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    value = Settings()  # type: ignore[call-arg]
    value.media_storage_root = tmp_path
    return value


# 上海 2026-12-13 10:00：11 月 14 至 27 日仓储账期已结束
T0 = datetime(2026, 12, 13, 2, 0, tzinfo=UTC)
A = S.STORE_A
STORES = {A: "ZZ1"}
ENV: dict[str, str] = {}
STORAGE_CSV = S.storage([(S.GTIN_1, "SKU-1", "1.00", "1.00", "0")])


class RoutedWalmart(FakeWalmart):
    """两类报表各给一个请求号；第一次查状态还在生成，第二次就绪；下载按请求号给对应的文件。"""

    def __init__(self) -> None:
        super().__init__()
        self.polls: dict[str, int] = {}
        self.storage_csv = STORAGE_CSV

    def __call__(self, store, key, *, params=None, body=None, submission_ref=None):
        params = dict(params or {})
        if key == "report_request_create":
            assert submission_ref
            if params["reportType"] == STORAGE:
                assert body
                start, end = (
                    datetime.fromisoformat(body[k]) for k in ("dataStartTime", "dataEndTime")
                )
                self.storage_csv = S.storage(
                    [(S.GTIN_1, "SKU-1", "1.00", "1.00", "0")],
                    days=(end.date() - start.date()).days + 1,
                )
            self.calls.append((store, key, params))
            rid = "r-" + params["reportType"].replace("_", "-")  # 请求号只许字母数字和连字符
            return _Result(200, {"requestId": rid, "requestStatus": "RECEIVED"})
        if key == "report_request_status_get":
            self.calls.append((store, key, params))
            rid = params["requestId"]
            self.polls[rid] = self.polls.get(rid, 0) + 1
            return _Result(200, {"requestStatus": "READY" if self.polls[rid] > 1 else "INPROGRESS"})
        if key == "report_download":
            self.calls.append((store, key, params))
            blob = (
                self.storage_csv if params["requestId"] == "r-WFS-STORAGE-FEE" else SETTLEMENT_CSV
            )
            return _Result(200, None, _zip(blob))
        return super().__call__(store, key, params=params, body=body)


def _register(session: Session, *, schedule: bool) -> IntegrationSyncConfig:
    IntegrationCatalogService(session).bootstrap_walmart_wfs_fee_governance()
    interface = session.scalars(
        select(IntegrationInterface).where(
            IntegrationInterface.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
        )
    ).one()
    config = session.scalars(
        select(IntegrationSyncConfig).where(IntegrationSyncConfig.interface_id == interface.id)
    ).one()
    interface.outbound_enabled = True
    config.is_enabled = True
    config.schedule_enabled = schedule
    config.schedule_cron = "*/5 * * * *" if schedule else None  # 库约束：开定时必须有 cron
    session.flush()
    return config


def _execute(
    session: Session, run: IntegrationSyncRun, clock: Clock, ctx: steps.StepContext
) -> list[str]:
    """队列执行一次运行：处理器排期 + 投步骤（收下来），再一步一步跑（代替 Celery）。"""
    sent: list[Any] = []
    run.status = "running"
    handler = WalmartWfsFeeReportsHandler(
        session,
        store_codes=STORES,
        dispatch=sent.append,
        review_accelerator_enabled=False,
        clock=clock,
    )
    handler._preflight = lambda run_, interface_: session.get(IntegrationSyncConfig, run.config_id)  # type: ignore[method-assign]
    handler.execute(run, object())  # type: ignore[arg-type]
    return [steps.run_step(session, item.job_id, item.token, ctx) for item in sent]


def _press(session: Session, clock: Clock, ctx: steps.StepContext) -> list[str]:
    runs: list[UUID] = []
    page.start_pull(
        session,
        actor="u-fin",
        request_id="r",
        now=clock(),
        stores=STORES,
        env=ENV,
        dispatch=runs.append,
    )
    assert len(runs) == 1
    return _execute(session, session.get(IntegrationSyncRun, runs[0]), clock, ctx)


def _schedule_tick(
    session: Session, config: IntegrationSyncConfig, clock: Clock, ctx: steps.StepContext
) -> list[str]:
    run = IntegrationSyncRun(
        config_id=config.id,
        interface_id=config.interface_id,
        provider="walmart",
        interface_key=WALMART_WFS_FEE_SYNC_SPEC.interface_key,
        source_account_ref=config.source_account_ref,
        trigger_type="schedule",
        status="queued",
        idempotency_key=f"wfs-{uuid4()}",
        queued_at=clock(),
    )
    session.add(run)
    session.flush()
    return _execute(session, run, clock, ctx)


def _statuses(session: Session) -> dict[str, str]:
    session.expire_all()
    return {j.report_type: j.status for j in session.scalars(select(WalmartWfsReportJob)).all()}


def test_schedule_on_one_press_then_ticks_import_both_reports(session, settings, monkeypatch):
    monkeypatch.setattr(
        "app.modules.wfs_fees.report_sync.backfill.full_pull_allowed", lambda *a: a[1] == "u-fin"
    )
    from tests.modules.wfs_fees.test_scoped_backfill import _storage_file

    _storage_file(session, A, "2026-10-24", "2026-12-04")
    config = _register(session, schedule=True)
    clock, walmart = Clock(T0), RoutedWalmart()
    ctx = _ctx(settings, walmart, clock)
    status = page.sync_status(session, now=T0, stores=STORES, env=ENV)
    assert status.schedule_enabled is True
    _press(session, clock, ctx)
    assert set(_statuses(session)) == {SETTLEMENT, STORAGE}
    for _ in range(20):
        if set(_statuses(session).values()) == {"imported"}:
            break
        clock.now += timedelta(minutes=6)
        _schedule_tick(session, config, clock, ctx)
    assert _statuses(session) == {SETTLEMENT: "imported", STORAGE: "imported"}
    assert walmart.count("report_request_create") == 2  # 每类只下一单


def test_schedule_off_each_press_moves_one_step_until_done_then_nothing_to_pull(
    session, settings, monkeypatch
):
    monkeypatch.setattr(
        "app.modules.wfs_fees.report_sync.backfill.full_pull_allowed", lambda *a: a[1] == "u-fin"
    )
    from tests.modules.wfs_fees.test_scoped_backfill import _storage_file

    _storage_file(session, A, "2026-10-24", "2026-12-04")
    _register(session, schedule=False)
    clock, walmart = Clock(T0), RoutedWalmart()
    ctx = _ctx(settings, walmart, clock)
    assert page.sync_status(session, now=T0, stores=STORES, env=ENV).schedule_enabled is False
    presses = 0
    for _ in range(20):
        if _statuses(session) and set(_statuses(session).values()) == {"imported"}:
            break
        results = _press(session, clock, ctx)  # 不被 409 拒
        presses += 1
        assert len(results) <= 1  # 每点一次只推进一步
        clock.now += timedelta(minutes=6)
    assert _statuses(session) == {SETTLEMENT: "imported", STORAGE: "imported"}
    assert presses >= 6 and walmart.count("report_request_create") == 2
    status = page.sync_status(session, now=clock(), stores=STORES, env=ENV)
    assert status.planned == [] and status.unfinished == 0
    with pytest.raises(WfsFeeError) as nothing:
        page.start_pull(
            session,
            actor="u-fin",
            request_id="r",
            now=clock(),
            stores=STORES,
            env=ENV,
            dispatch=lambda _: None,
        )
    assert nothing.value.code == "WFS_REPORT_NOTHING_TO_PULL"
