"""WFS 费用明细页面「立即拉取」和「拉取记录」（WF-2）走真实 PostgreSQL（没配测试库就跳过）。

不调沃尔玛、不投真队列，全部合成数据。覆盖：没打开 / 没有能拉的店直接拒；确认框的店数和类型；
一键全拉建一次手动运行、已有在跑的不另开；手动运行不等 01:00、任务行记发起人（处理器改动在 #427）；
当天拉过的跳过（再按一次 = 没有要拉的）；队列不可用；拉取记录筛选和分页；线路未就绪、失败提示。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

import tests.modules.wfs_fees.synth as S
from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.integration_sync.catalog import IntegrationCatalogService
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
)
from app.modules.integration_sync.tasks import TaskDispatchError
from app.modules.integration_sync.walmart_wfs_fee_catalog import WALMART_WFS_FEE_SYNC_SPEC
from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from app.modules.wfs_fees.report_sync import page
from app.modules.wfs_fees.report_sync.planner import SETTLEMENT, STORAGE
from app.modules.wfs_fees.service import SOURCE_REF, WfsFeeError

# 上海 2026-12-13 00:30：定时要等 01:00，手动不等；11 月仓储账期已结束
T0 = datetime(2026, 12, 12, 16, 30, tzinfo=UTC)
A, B = S.STORE_A, S.STORE_B
CODES = {A: "ZZ1", B: "ZZ2"}
ENV: dict[str, str] = {}  # 评价加速器关、回看天数默认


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


def _register(session: Session, *, enabled: bool) -> IntegrationSyncConfig:
    IntegrationCatalogService(session).bootstrap_walmart_wfs_fee_governance()
    interface = session.scalars(
        select(IntegrationInterface).where(
            IntegrationInterface.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
        )
    ).one()
    config = session.scalars(
        select(IntegrationSyncConfig).where(IntegrationSyncConfig.interface_id == interface.id)
    ).one()
    interface.outbound_enabled = enabled
    config.is_enabled = enabled
    session.flush()
    return config


def _counts(items) -> dict[str, int]:
    return {item.report_type: item.count for item in items}


def _press(session: Session, sent: list[UUID], stores=CODES, actor: str = "u-fin"):
    return page.start_pull(
        session,
        actor=actor,
        request_id="r",
        now=T0,
        stores=stores,
        env=ENV,
        dispatch=sent.append,
    )


@dataclass
class _Config:
    batch_size: int | None = None


def _run_manual(session: Session, run_id: UUID, now: datetime = T0) -> str:
    """模拟队列拿到这次手动运行：跑处理器（不投真 Celery）。"""
    from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
        WalmartWfsFeeReportsHandler,
    )

    run = session.get(IntegrationSyncRun, run_id)
    assert run is not None
    run.status = "running"
    steps: list[Any] = []
    handler = WalmartWfsFeeReportsHandler(
        session,
        store_codes=CODES,
        dispatch=steps.append,
        review_accelerator_enabled=False,
        clock=lambda: now,
    )
    handler._preflight = lambda run_, interface_: _Config()  # type: ignore[method-assign]
    return handler.execute(run, object())  # type: ignore[arg-type]


def test_refused_until_the_task_is_on_and_a_store_can_run(session):
    sent: list[UUID] = []
    with pytest.raises(WfsFeeError) as off:
        _press(session, sent)
    assert (off.value.code, off.value.status_code) == ("WFS_REPORT_TASK_DISABLED", 409)
    _register(session, enabled=False)
    with pytest.raises(WfsFeeError) as still_off:
        _press(session, sent)
    assert still_off.value.code == "WFS_REPORT_TASK_DISABLED"
    _register(session, enabled=True)
    with pytest.raises(WfsFeeError) as no_store:
        _press(session, sent, stores={})
    assert (no_store.value.code, no_store.value.status_code) == ("WFS_REPORT_NO_STORES", 409)
    assert sent == []
    assert session.scalars(select(WalmartWfsReportJob)).all() == []


def test_confirm_box_shows_store_count_and_report_types(session):
    S.storage_bill(session, A, B)
    _register(session, enabled=True)
    status = page.sync_status(session, now=T0, stores=CODES, env=ENV)
    assert status.enabled is True and status.stores == ["ZZ1", "ZZ2"]
    assert _counts(status.planned) == {SETTLEMENT: 2, STORAGE: 2}
    assert status.skipped_today == [] and status.running is False and status.last_run is None
    # 只算不写
    assert session.scalars(select(WalmartWfsReportJob)).all() == []


def test_one_press_pulls_everything_and_a_second_press_never_doubles(session, monkeypatch):
    monkeypatch.setattr(
        "app.modules.wfs_fees.report_sync.backfill.full_pull_allowed", lambda *a: a[1] == "u-fin"
    )
    S.storage_bill(session, A, B)
    _register(session, enabled=True)
    sent: list[UUID] = []
    first = _press(session, sent)
    assert first.started is True and first.running is True and len(sent) == 1
    run = session.get(IntegrationSyncRun, sent[0])
    assert run is not None and (run.trigger_type, run.requested_by) == ("manual", "u-fin")
    second = _press(session, sent)
    assert second.started is False and second.running is True and len(sent) == 1

    # 队列跑这次手动运行：上海 00:30 也排（定时要等 01:00），任务行记发起人
    assert _run_manual(session, sent[0]) == "succeeded"
    jobs = session.scalars(select(WalmartWfsReportJob)).all()
    assert sorted((j.store_code, j.report_type) for j in jobs) == [
        ("ZZ1", SETTLEMENT),
        ("ZZ1", STORAGE),
        ("ZZ2", SETTLEMENT),
        ("ZZ2", STORAGE),
    ]
    assert {(j.origin, j.requested_by) for j in jobs} == {("manual", "u-fin")}
    storage = next(j for j in jobs if j.report_type == STORAGE)
    assert (storage.period_start, storage.period_end) == (date(2026, 10, 24), date(2026, 10, 30))

    # 当天拉过的不重复建报表；但还有未完成任务时再按 = 再建一次手动运行推进它们（终审 P1）
    later = T0 + timedelta(hours=2)
    status = page.sync_status(session, now=later, stores=CODES, env=ENV)
    assert status.planned == [] and _counts(status.skipped_today) == {SETTLEMENT: 2, STORAGE: 2}
    assert status.running is False and status.last_run is not None
    assert status.last_run.status == "succeeded" and status.unfinished == 4
    again = page.start_pull(
        session,
        actor="u-fin",
        request_id="r",
        now=later,
        stores=CODES,
        env=ENV,
        dispatch=sent.append,
    )
    assert again.started is True and len(sent) == 2
    assert session.scalars(select(WalmartWfsReportJob)).all().__len__() == 4  # 没有新建报表
    # This fixture now covers all remaining weeks so the second press has no gap.
    from tests.modules.wfs_fees.test_scoped_backfill import _storage_file

    for store in CODES:
        _storage_file(session, store, "2026-10-31", "2026-12-11")
    _run_manual(session, sent[1], later)
    for job in session.scalars(select(WalmartWfsReportJob)).all():
        job.status = "imported"
    session.flush()
    with pytest.raises(WfsFeeError) as nothing:
        page.start_pull(
            session,
            actor="u-fin",
            request_id="r",
            now=later,
            stores=CODES,
            env=ENV,
            dispatch=sent.append,
        )
    assert (nothing.value.code, nothing.value.status_code) == ("WFS_REPORT_NOTHING_TO_PULL", 409)
    assert len(sent) == 2


def test_two_presses_at_once_still_open_one_run(session, monkeypatch):
    """审核 P3-3：第二个人读状态时还没看到第一次的运行，锁住配置再查一次，不另开。"""
    _register(session, enabled=True)
    sent: list[UUID] = []
    _press(session, sent)
    assert len(sent) == 1
    real = page.sync_status
    calls = {"n": 0}

    def stale(*args, **kwargs):
        result = real(*args, **kwargs)
        calls["n"] += 1
        if calls["n"] == 1:  # 第一次读到的是旧状态：没在跑
            result.running = False
        return result

    monkeypatch.setattr(page, "sync_status", stale)
    second = _press(session, sent)
    assert second.started is False and second.running is True
    assert len(sent) == 1
    runs = session.scalars(
        select(IntegrationSyncRun).where(
            IntegrationSyncRun.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
        )
    ).all()
    assert len(runs) == 1


def test_queue_down_is_reported(session):
    _register(session, enabled=True)

    def down(_run_id: UUID) -> None:
        raise TaskDispatchError("SYNC_DISPATCH_FAILED")

    with pytest.raises(WfsFeeError) as failed:
        page.start_pull(
            session, actor="u", request_id="r", now=T0, stores=CODES, env=ENV, dispatch=down
        )
    assert (failed.value.code, failed.value.status_code) == ("WFS_REPORT_DISPATCH_UNAVAILABLE", 503)


def _job(session: Session, store: str, report_type: str, status: str, **kw: Any):
    job = WalmartWfsReportJob(
        source_account_ref=SOURCE_REF,
        store_id=store,
        store_code=CODES[store],
        report_type=report_type,
        period_start=kw.pop("period_start", date(2026, 10, 1)),
        period_end=kw.pop("period_end", date(2026, 10, 31)),
        origin=kw.pop("origin", "schedule"),
        requested_by=kw.pop("requested_by", "walmart-wfs-report-sync"),
        status=status,
        next_action_at=T0,
        created_at=kw.pop("created_at", T0 - timedelta(days=3)),
        updated_at=kw.pop("updated_at", T0 - timedelta(days=1)),
        **kw,
    )
    session.add(job)
    session.flush()
    return job


def test_records_filter_page_and_warnings(session):
    _job(session, A, SETTLEMENT, "imported", file_ids=["f1"])
    _job(
        session,
        A,
        STORAGE,
        "failed",
        error_code="WFS_STORAGE_DAYS_MISMATCH",
        warnings=[{"text": "天数不符：30 ≠ 31", "known": False}],
        created_at=T0 - timedelta(days=2),
    )
    _job(session, B, SETTLEMENT, "queued", created_at=T0 - timedelta(days=1))
    everything = page.list_jobs(session)
    assert everything.total == 3
    assert [j.store_code for j in everything.items] == ["ZZ2", "ZZ1", "ZZ1"]  # 新的在前
    failed = page.list_jobs(session, statuses=["failed"])
    assert failed.total == 1 and failed.items[0].warnings == ["天数不符：30 ≠ 31"]
    assert failed.items[0].error_code == "WFS_STORAGE_DAYS_MISMATCH"
    mine = page.list_jobs(session, store_codes=["ZZ1"], report_types=[SETTLEMENT])
    assert mine.total == 1 and mine.items[0].file_count == 1
    second = page.list_jobs(session, page=2, page_size=2)
    assert (second.total, len(second.items), second.page_size) == (3, 1, 2)
    assert page.list_jobs(session, page_size=10_000).page_size == page.MAX_PAGE_SIZE


def test_records_show_who_pressed_by_name(session):
    """审核 P3-2：手动发起的显示用户名；不是用户编号的不查（页面只写「手动」）。"""
    user_id = session.execute(
        text(
            "insert into app_users (username, password_hash, is_active, created_at, updated_at,"
            " display_name) values ('synthetic-wfs', 'synthetic', 0, now(), now(), '财务甲')"
            " returning id"
        )
    ).scalar_one()
    _job(session, A, SETTLEMENT, "queued", origin="manual", requested_by=str(user_id))
    _job(session, B, SETTLEMENT, "queued", origin="manual", requested_by="preview-user")
    _job(session, B, STORAGE, "queued")
    by_store = {(j.store_code, j.report_type): j for j in page.list_jobs(session).items}
    assert by_store[("ZZ1", SETTLEMENT)].requested_by_name == "财务甲"
    assert by_store[("ZZ2", SETTLEMENT)].requested_by_name is None
    assert by_store[("ZZ2", STORAGE)].requested_by_name is None


def test_status_flags_route_not_ready_and_recent_failures(session):
    since = T0 - timedelta(hours=2)
    _job(
        session,
        A,
        SETTLEMENT,
        "queued",
        error_code="WFS_REPORT_ROUTE_SSH_FAILED",
        warnings=[{"text": "线路未就绪", "route_not_ready_since": since.isoformat()}],
    )
    _job(session, A, STORAGE, "failed", error_code="WFS_REPORT_CANCELLED_BY_USER", updated_at=T0)
    _job(session, B, STORAGE, "failed", updated_at=T0 - timedelta(days=2))
    _job(session, B, SETTLEMENT, "failed", updated_at=T0 - timedelta(days=8))  # 7 天外不算
    status = page.sync_status(session, now=T0, stores=CODES, env=ENV)
    assert [(n.store_code, n.error_code, n.since) for n in status.not_ready] == [
        ("ZZ1", "WFS_REPORT_ROUTE_SSH_FAILED", since)
    ]
    assert status.failed_7d == 1 and status.active_jobs == 1 and status.enabled is False
