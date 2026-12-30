"""WFS 费用报表自动拉取（WF-1）走真实 PostgreSQL（没配测试库就跳过）。

假的 call_walmart（不调真接口），全部合成数据。覆盖：一条龙、复用不下单、下单后被杀 → 下一轮复用、
一小时一单、429 顺延、同一步投两次只调一次、软超时只记这家店、12 次失败、查状态两段间隔和 6 小时、
一轮投几步、个人信息拦下、仓储费天数不等不导入、结算报表重拉不多行且原件照存、「无新行不存原件」、
评价加速器翻页写快照、排期幂等、任务中心登记。
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

import tests.modules.wfs_fees.synth as S
from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot
from app.modules.wfs_fees.models import WalmartWfsFeeFile, WalmartWfsFeeLine
from app.modules.wfs_fees.report_models import REVIEW_ACCELERATOR, WalmartWfsReportJob
from app.modules.wfs_fees.report_sync import steps
from app.modules.wfs_fees.report_sync.planner import SETTLEMENT, STORAGE
from app.modules.wfs_fees.report_sync.schedule import preview, schedule
from app.modules.wfs_fees.service import SOURCE_REF, WfsFeeService

T0 = datetime(2026, 12, 12, 2, 0, tzinfo=UTC)  # 上海 10:00
A, B = S.STORE_A, S.STORE_B
CODES = {A: "HK9901", B: "HK9902"}
OCT = (date(2026, 10, 3), date(2026, 10, 16))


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


@dataclass
class _Result:
    status_code: int
    data: Any = None
    zip_bytes: bytes | None = None
    provider_error: Any = None


class Killed(BaseException):  # noqa: N818 - 模拟进程被硬杀（不是 Exception，步骤里拦不住）
    pass


class SoftTimeout(Exception):  # noqa: N818 - 模拟 Celery 软超时
    pass


@pytest.fixture(autouse=True)
def fake_gateway_receipts(monkeypatch):
    import json

    monkeypatch.setenv("SZZSBJ_WALMART_SCF_STORE_ID_MAP", json.dumps(CODES))
    monkeypatch.setenv("SZZSBJ_WALMART_AUTO_APPROVAL_STORES", ",".join(CODES.values()))
    # FakeWalmart has no gateway ledger. Real ledger binding is exercised in
    # test_wfs_gateway_rollout, outside this module-local fixture.
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")

    def check(session, job, data, body):
        assert job.submission_ref == steps.receipt.reference(job)
        assert job.request_id

    monkeypatch.setattr(steps.receipt, "verify_receipt", check)


class FakeWalmart:
    """按操作 key 给响应（和生产的 WalmartGateway.call 同形）。

    记下每次调用（店铺代码、操作、参数）。
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.requests: list[dict[str, Any]] = []
        self.post: Any = lambda body: _Result(
            200, {"requestId": "r-new", "requestStatus": "RECEIVED"}
        )
        self.status: Any = lambda rid: _Result(200, {"requestStatus": "READY"})
        self.download: Any = lambda rid: _Result(200, None, b"")
        self.review: Any = lambda status, scroll, body: _Result(200, {"items": []})
        self.fail: str | None = None  # 设了就每次都抛这个线路码（模拟子服务器线路的错误）

    def __call__(self, store, key, *, params=None, body=None, submission_ref=None):
        params = dict(params or {})
        self.calls.append((store, key, params))
        if self.fail is not None:
            raise Coded(self.fail)
        if key == "report_requests_list":
            return _Result(200, {"requests": list(self.requests)})
        if key == "report_request_create":
            assert submission_ref and submission_ref.startswith("wfs:report:")
            assert params == {"reportType": params["reportType"], "reportVersion": "v1"}
            return self.post(body)
        if key == "report_request_status_get":
            return self.status(params["requestId"])
        if key == "report_download":
            return self.download(params["requestId"])
        if key == "review_accelerator_items":
            return self.review(body["filter"]["itemStatus"], params["scrollId"], body)
        raise AssertionError(key)

    def count(self, key: str) -> int:
        return sum(1 for _, k, _ in self.calls if k == key)


class Coded(RuntimeError):
    """和 GatewayError 一样带稳定码。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _zip(content: bytes, name: str = "report.csv") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(name, content)
    return out.getvalue()


def _ctx(settings: Settings, walmart: FakeWalmart, clock: Clock, **kw: Any) -> steps.StepContext:
    return steps.StepContext(
        walmart=walmart,
        service_factory=lambda session: WfsFeeService(session, settings),
        now=clock,
        soft_timeout_errors=(SoftTimeout,),
        **kw,
    )


def _job(
    session: Session,
    report_type: str = SETTLEMENT,
    period: tuple[date, date] = OCT,
    store: str = A,
    **kw: Any,
) -> WalmartWfsReportJob:
    values: dict[str, Any] = {
        "source_account_ref": SOURCE_REF,
        "store_id": store,
        "store_code": CODES[store],
        "report_type": report_type,
        "period_start": period[0],
        "period_end": period[1],
        "origin": "schedule",
        "requested_by": "synthetic",
        "status": "queued",
        "next_action_at": T0,
        "created_at": T0,
        "updated_at": T0,
    }
    values.update(kw)
    job = WalmartWfsReportJob(**values)
    session.add(job)
    session.flush()
    return job


def _tick(session: Session, ctx: steps.StepContext, clock: Clock, **kw: Any) -> list[str]:
    claimed = steps.claim_due(session, clock(), **kw)
    session.commit()
    return [steps.run_step(session, item.job_id, item.token, ctx) for item in claimed]


def _requested(rid: str, period: tuple[date, date], status: str, submitted: datetime):
    return {
        "requestId": rid,
        "requestStatus": status,
        "requestSubmissionDate": submitted.isoformat().replace("+00:00", "Z"),
        "payload": {
            "dataStartTime": f"{period[0]}T00:00:00.000Z",
            "dataEndTime": f"{period[1]}T23:59:59.000Z",
        },
    }


SETTLEMENT_CSV = S.settlement(
    [
        S.fee("WFSReturnProcessingFee", "2026-10-07", "-0.55", gtin=S.GTIN_1, ref="R1"),
        S.fee("FulfillmentFee", "2026-10-07", "-3.45", gtin=S.GTIN_1, ref="F1"),
    ]
)


# ---------------------------------------------------------------- 一条龙


def test_chain_submit_poll_download_import_and_settlement_always_archived(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    walmart.status = lambda rid: _Result(200, {"requestStatus": "INPROGRESS"})
    walmart.download = lambda rid: _Result(200, None, _zip(SETTLEMENT_CSV))
    ctx = _ctx(settings, walmart, clock)
    job = _job(session)

    assert _tick(session, ctx, clock) == ["submitted"]
    assert job.status == "submitted" and job.request_id == "r-new"
    # 列请求只要 30 天内提交的（审核 P3-2）
    assert walmart.calls[0][1:] == (
        "report_requests_list",
        {"reportType": "SETTLEMENT"},
    )
    assert job.last_post_at == T0 and job.dispatched_at is None
    assert walmart.count("report_request_create") == 1

    clock.now = T0 + timedelta(minutes=5)
    assert _tick(session, ctx, clock) == ["pending"]
    assert job.next_action_at == clock.now + steps.FAST_POLL

    walmart.status = lambda rid: _Result(200, {"requestStatus": "READY"})
    clock.now += steps.FAST_POLL
    assert _tick(session, ctx, clock) == ["ready"]
    clock.now += timedelta(minutes=1)
    assert _tick(session, ctx, clock) == ["imported"]
    assert job.status == "imported" and len(job.file_ids) == 1
    record = session.get(WalmartWfsFeeFile, UUID(job.file_ids[0]))
    assert record.origin == "sync" and record.sync_run_id == job.id
    assert record.storage_path is not None and not record.archive_skipped
    assert all(w["known"] for w in job.warnings)

    # 第二天同窗口重拉（内容多一行配送费、sha 不同）：不多出行，结算报表原件照存（甲）
    again = (
        SETTLEMENT_CSV
        + S.settlement(
            [S.fee("FulfillmentFee", "2026-10-08", "-3.45", gtin=S.GTIN_1, ref="F2")]
        ).split(b"\n", 1)[1]
    )
    walmart.download = lambda rid: _Result(200, None, _zip(again))
    second = _job(
        session,
        status="submitted",
        request_id="r-2",
        walmart_status="READY",
        submitted_at=clock.now,
        next_action_at=clock.now,
    )
    before = session.scalar(select(func.count()).select_from(WalmartWfsFeeLine))
    assert _tick(session, ctx, clock) == ["imported"]
    assert session.scalar(select(func.count()).select_from(WalmartWfsFeeLine)) == before
    record = session.get(WalmartWfsFeeFile, UUID(second.file_ids[0]))
    assert record.storage_path is not None and not record.archive_skipped


def test_settlement_with_no_new_rows_is_still_archived(session, settings, tmp_path):
    """导师回复 24「甲」：结算报表 rows_new = 0 也存原件（配送费行不入表，补贴基数要读原件）。"""
    clock, walmart = Clock(T0), FakeWalmart()
    ctx = _ctx(settings, walmart, clock)
    walmart.download = lambda rid: _Result(200, None, _zip(SETTLEMENT_CSV))
    _job(session, status="submitted", request_id="r1", walmart_status="READY")
    assert _tick(session, ctx, clock) == ["imported"]
    # 同一窗口第二天：只多一行配送费（不入表），服务费行全是旧的 → rows_new = 0，sha 不同
    only_fulfillment = (
        SETTLEMENT_CSV
        + S.settlement(
            [S.fee("FulfillmentFee", "2026-10-09", "-3.45", gtin=S.GTIN_1, ref="F3")]
        ).split(b"\n", 1)[1]
    )
    walmart.download = lambda rid: _Result(200, None, _zip(only_fulfillment))
    second = _job(
        session,
        status="submitted",
        request_id="r2",
        walmart_status="READY",
        period=(date(2026, 10, 3), date(2026, 10, 17)),
    )
    assert _tick(session, ctx, clock) == ["imported"]
    record = session.get(WalmartWfsFeeFile, UUID(second.file_ids[0]))
    assert record.rows_new == 0
    assert record.storage_path is not None and not record.archive_skipped
    assert (tmp_path / record.storage_path).read_bytes() == only_fulfillment


def test_sync_upload_without_new_rows_skips_the_archive_when_asked(session, settings, tmp_path):
    service = WfsFeeService(session, settings)
    empty = S.settlement([])
    result = service.upload(
        file_name="empty.csv",
        content=empty,
        actor="synthetic",
        request_id=None,
        store_id=A,
        origin="sync",
        archive_when_no_new=False,
    )
    record = session.get(WalmartWfsFeeFile, result.file_id)
    assert result.rows_new == 0
    assert record.storage_path is None and record.archive_skipped
    assert record.archive_skip_reason == "sync_no_new_lines"
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]
    # 有新行就照存
    result = service.upload(
        file_name="new.csv",
        content=SETTLEMENT_CSV,
        actor="synthetic",
        request_id=None,
        store_id=A,
        origin="sync",
        archive_when_no_new=False,
    )
    record = session.get(WalmartWfsFeeFile, result.file_id)
    assert result.rows_new > 0 and record.storage_path and not record.archive_skipped
    assert (tmp_path / record.storage_path).read_bytes() == SETTLEMENT_CSV


def test_archive_flag_must_match_the_path(session):
    session.add(
        WalmartWfsFeeFile(
            source_account_ref=SOURCE_REF,
            store_id=A,
            fee_source="settlement",
            origin="sync",
            file_name="x.csv",
            sha256="0" * 64,
            storage_path=None,
            archive_skipped=False,
            status="empty",
            actor="synthetic",
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()


def test_fulfillment_base_skips_files_without_an_archived_original(session, settings):
    service = WfsFeeService(session, settings)
    service.upload(
        file_name="empty.csv",
        content=S.settlement(
            [S.fee("WFSReturnProcessingFee", "2026-10-07", "-0.55", gtin=S.GTIN_1, ref="R9")]
        ),
        actor="synthetic",
        request_id=None,
        store_id=A,
        origin="sync",
    )
    record = session.scalars(select(WalmartWfsFeeFile)).one()
    record.storage_path, record.archive_skipped = None, True
    session.flush()
    row = WalmartWfsFeeLine(
        store_id=A,
        fee_type="DiscountAdjustment",
        detail="Discount for FulfillmentFee for OCT-03-26 to OCT-16-26",
    )
    assert service._fulfillment_base(row) is None


# ---------------------------------------------------------------- 下单：复用、被杀、限频、429


def test_existing_request_is_reused_without_ordering(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    walmart.requests = [_requested("r-old", OCT, "READY", T0 - timedelta(days=5))]
    job = _job(session)
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["reused"]
    assert job.request_id == "r-old" and job.walmart_status == "READY"
    assert job.next_action_at == T0
    assert walmart.count("report_request_create") == 0


def test_killed_after_posting_reuses_the_request_next_round(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()

    def post_then_die(body):
        walmart.requests.append(_requested("r-lost", OCT, "RECEIVED", clock()))
        raise Killed

    walmart.post = post_then_die
    ctx = _ctx(settings, walmart, clock)
    job = _job(session)
    with pytest.raises(Killed):
        _tick(session, ctx, clock)
    session.rollback()
    session.refresh(job)
    # 下单前 last_post_at 已落库；任务还是 queued，租约到期前不再投
    assert job.status == "queued" and job.last_post_at == T0 and job.dispatched_at is not None
    assert _tick(session, ctx, clock) == []
    clock.now = job.next_action_at
    assert _tick(session, ctx, clock) == ["reused"]
    assert job.request_id == "r-lost" and job.remote_failures == 0
    assert walmart.count("report_request_create") == 1


def test_one_order_per_store_and_type_per_hour(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    _job(
        session,
        period=(date(2026, 9, 1), date(2026, 9, 30)),
        status="imported",
        last_post_at=T0 - timedelta(minutes=10),
    )
    job = _job(session)
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["deferred_rate_window"]
    assert job.status == "queued" and job.next_action_at == T0 + timedelta(minutes=51)
    assert walmart.count("report_request_create") == 0
    # 另一类报表不受影响
    other = _job(session, STORAGE, store=B)
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["submitted"]
    assert other.status == "submitted"


def test_429_only_defers(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    walmart.post = lambda body: _Result(429)
    job = _job(session)
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["rate_limited"]
    assert job.status == "queued" and job.remote_failures == 0
    assert job.next_action_at == T0 + steps.RATE_WAIT


# ---------------------------------------------------------------- 投递：防重复、超时、上限


def test_same_step_dispatched_twice_calls_walmart_once(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    ctx = _ctx(settings, walmart, clock)
    job = _job(session)
    (item,) = steps.claim_due(session, T0)
    session.commit()
    assert job.next_action_at == T0 + timedelta(seconds=item.hard_limit + steps.LEASE_GRACE_SECONDS)
    assert steps.run_step(session, item.job_id, item.token, ctx) == "submitted"
    assert steps.run_step(session, item.job_id, item.token, ctx) == "stale"
    assert steps.run_step(session, item.job_id, uuid4(), ctx) == "stale"
    assert walmart.count("report_requests_list") == 1
    assert walmart.count("report_request_create") == 1


def test_soft_timeout_records_this_store_only_and_twelve_failures_fail(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    ctx = _ctx(settings, walmart, clock)

    def slow(rid):
        raise SoftTimeout

    walmart.status = slow
    stuck = _job(session, status="submitted", request_id="r-a", submitted_at=T0)
    fine = _job(session, STORAGE, store=B)
    assert sorted(_tick(session, ctx, clock, max_steps=2)) == ["remote_failure", "submitted"]
    assert stuck.remote_failures == 1 and stuck.error_code == "WFS_REPORT_STEP_TIMEOUT"
    assert stuck.next_action_at == T0 + steps.REMOTE_RETRY
    assert fine.status == "submitted"
    stuck.remote_failures = steps.MAX_REMOTE_FAILURES - 1
    clock.now = stuck.next_action_at
    session.flush()
    _tick(session, ctx, clock, max_steps=2)  # 两家店同时到点，一轮默认只投 1 步
    assert stuck.status == "failed" and stuck.finished_at == clock.now


def test_unfinished_step_counts_as_timeout_when_redispatched(session, settings):
    clock = Clock(T0)
    job = _job(session, dispatched_at=T0 - timedelta(minutes=4), dispatch_token=uuid4())
    (item,) = steps.claim_due(session, T0)
    assert job.remote_failures == 1 and job.error_code == "WFS_REPORT_STEP_TIMEOUT"
    assert item.token == job.dispatch_token and job.dispatched_at == clock.now


def test_claim_limits_steps_downloads_and_one_step_per_store(session):
    _job(session, store=A)
    _job(session, STORAGE, store=A)
    _job(session, store=B)
    assert len(steps.claim_due(session, T0, max_steps=5)) == 2  # A 一步、B 一步
    session.rollback()

    for store in (A, B):
        _job(session, store=store, status="submitted", request_id="r", walmart_status="READY")
    claimed = steps.claim_due(session, T0, max_steps=5)
    assert [c.step for c in claimed] == [steps.STEP_DOWNLOAD]
    session.rollback()

    for store in (A, B):
        _job(session, store=store)
    assert len(steps.claim_due(session, T0, max_steps=1)) == 1


# ---------------------------------------------------------------- 查状态


@pytest.mark.parametrize(
    ("age", "walmart_status", "outcome", "wait"),
    [
        (timedelta(minutes=10), "RECEIVED", "pending", steps.FAST_POLL),
        (timedelta(minutes=40), "INPROGRESS", "pending", steps.SLOW_POLL),
        (timedelta(hours=6, minutes=1), "RECEIVED", "failed", None),
        (timedelta(minutes=10), "ERROR", "failed", None),
    ],
)
def test_poll_intervals_six_hours_and_walmart_error(
    session, settings, age, walmart_status, outcome, wait
):
    clock, walmart = Clock(T0), FakeWalmart()
    walmart.status = lambda rid: _Result(200, {"requestStatus": walmart_status})
    job = _job(session, status="submitted", request_id="r-a", submitted_at=T0 - age)
    assert _tick(session, _ctx(settings, walmart, clock), clock) == [outcome]
    if wait is None:
        assert job.status == "failed"
        assert job.error_code in {"WFS_REPORT_NOT_GENERATED", "WFS_REPORT_WALMART_ERROR"}
    else:
        assert job.next_action_at == T0 + wait


# ---------------------------------------------------------------- 下载后


def test_pii_hit_blocks_without_storing_or_importing(session, settings, tmp_path):
    clock, walmart = Clock(T0), FakeWalmart()
    leaked = b"Order ID,Customer Name\n1,Somebody\n"
    walmart.download = lambda rid: _Result(200, None, _zip(leaked))
    job = _job(session, status="submitted", request_id="r", walmart_status="READY")
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["pii_blocked"]
    assert job.status == "pii_blocked" and "Customer Name" in job.warnings[0]["text"]
    assert "Somebody" not in str(job.warnings)
    assert session.scalar(select(func.count()).select_from(WalmartWfsFeeFile)) == 0
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]


def test_storage_days_mismatch_is_not_imported(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    rows = [(S.GTIN_1, "SKU-1", "1.00", "1.00", "0")]  # 合成行写 14 天
    walmart.download = lambda rid: _Result(200, None, _zip(S.storage(rows)))
    month = (date(2026, 11, 1), date(2026, 11, 30))
    job = _job(session, STORAGE, month, status="submitted", request_id="r", walmart_status="READY")
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["failed"]
    assert job.error_code == "WFS_STORAGE_DAYS_MISMATCH"
    assert session.scalar(select(func.count()).select_from(WalmartWfsFeeFile)) == 0
    # 天数对得上（14 天的期）就导入
    walmart.download = lambda rid: _Result(200, None, _zip(S.storage(rows)))
    ok = _job(session, STORAGE, OCT, status="submitted", request_id="r2", walmart_status="READY")
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["imported"]
    assert ok.status == "imported"


def test_too_large_fails_at_once_without_retrying(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()

    def too_large(rid):
        raise Coded("WFS_EXEC_DOWNLOAD_TOO_LARGE")

    walmart.download = too_large
    job = _job(session, status="submitted", request_id="r", walmart_status="READY")
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["failed"]
    assert job.status == "failed" and job.error_code == "WFS_REPORT_TOO_LARGE"
    assert job.remote_failures == 0 and "体积上限" in job.warnings[0]["text"]


def test_redownload_after_interrupted_import_ends_imported_on_the_same_file(session, settings):
    """审核 P3-3：导入已提交、收尾前被打断 → 下一轮重下同一份 → 按同一文件收尾为 imported。"""
    clock, walmart = Clock(T0), FakeWalmart()
    walmart.download = lambda rid: _Result(200, None, _zip(SETTLEMENT_CSV))
    ctx = _ctx(settings, walmart, clock)
    first = _job(session, status="submitted", request_id="r1", walmart_status="READY")
    assert _tick(session, ctx, clock) == ["imported"]
    again = _job(
        session,
        status="submitted",
        request_id="r1",
        walmart_status="READY",
        period=(date(2026, 10, 3), date(2026, 10, 17)),
    )
    assert _tick(session, ctx, clock) == ["imported"]
    assert again.file_ids == first.file_ids
    assert session.scalar(select(func.count()).select_from(WalmartWfsFeeFile)) == 1


def test_dispatch_failure_releases_the_step_without_counting_a_failure(session):
    """审核 P3-1：broker 不可用时就地还原，下一轮照常投，不记远端失败。"""
    from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
        WalmartWfsFeeReportsHandler,
    )

    job = _job(session)
    (item,) = steps.claim_due(session, T0)
    session.commit()
    WalmartWfsFeeReportsHandler(session, clock=lambda: T0)._release(item)
    assert job.dispatch_token is None and job.dispatched_at is None
    assert job.next_action_at == T0 and job.remote_failures == 0
    (again,) = steps.claim_due(session, T0)
    assert again.job_id == job.id and job.remote_failures == 0


def test_import_error_retries_then_fails_after_twelve(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    walmart.download = lambda rid: _Result(200, None, b"PK-not-a-zip")
    job = _job(session, status="submitted", request_id="r", walmart_status="READY")
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["import_failure"]
    assert job.import_failures == 1 and job.status == "submitted"
    job.import_failures = steps.MAX_IMPORT_FAILURES - 1
    clock.now = job.next_action_at
    session.flush()
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["failed"]


# ---------------------------------------------------------------- 评价加速器


def test_review_accelerator_pages_and_writes_snapshots_with_date_range(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    pages = {
        "*": {"items": [{"itemId": "1", "sku": "S1", "reviewsCollected": 2}], "nextScrollId": "n"},
        "n": {"items": []},
    }
    walmart.review = lambda status, scroll, body: _Result(200, pages[scroll])
    day = date(2026, 12, 12)
    job = _job(session, REVIEW_ACCELERATOR, (day, day))
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["imported"]
    snap = session.scalars(select(ReviewAcceleratorSnapshot)).one()
    assert (snap.item_id, snap.reviews_collected, snap.date_range) == ("1", 2, "7DAYS")
    assert snap.snapshot_date == day and job.status == "imported"
    assert walmart.count("review_accelerator_items") == 2


# ---------------------------------------------------------------- 排期、登记


def test_schedule_is_idempotent_and_records_store_codes(session):
    S.storage_bill(session, A, B)
    first = schedule(session, T0, CODES)
    assert len(first) == 4
    assert schedule(session, T0 + timedelta(minutes=5), CODES) == []
    jobs = session.scalars(select(WalmartWfsReportJob)).all()
    assert {(j.store_id, j.store_code) for j in jobs} == set(CODES.items())
    assert all(j.status == "queued" and j.origin == "schedule" for j in jobs)


def test_bootstrap_registers_disabled_and_is_idempotent(session):
    from app.modules.integration_sync.catalog import IntegrationCatalogService

    service = IntegrationCatalogService(session)
    first = service.bootstrap_walmart_wfs_fee_governance()
    assert first == ("created", "created", "created")
    assert service.bootstrap_walmart_wfs_fee_governance()[2] == "unchanged"


def test_task_centre_accepts_manual_runs_and_refuses_backfill(session):
    """任务中心「立即同步」和页面「立即拉取」都靠手动运行；补数据不接（排期自己算日期）。"""
    from app.core.api import ApiError
    from app.modules.integration_sync.catalog import IntegrationCatalogService
    from app.modules.integration_sync.models import (
        IntegrationInterface,
        IntegrationSyncConfig,
        IntegrationSyncRun,
    )
    from app.modules.integration_sync.schemas import BackfillRequest, TriggerRequest
    from app.modules.integration_sync.service import IntegrationSyncService
    from app.modules.integration_sync.walmart_wfs_fee_catalog import WALMART_WFS_FEE_SYNC_SPEC

    IntegrationCatalogService(session).bootstrap_walmart_wfs_fee_governance()
    interface = session.scalars(
        select(IntegrationInterface).where(
            IntegrationInterface.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
        )
    ).one()
    config = session.scalars(
        select(IntegrationSyncConfig).where(IntegrationSyncConfig.interface_id == interface.id)
    ).one()
    service = IntegrationSyncService(session)
    refs = frozenset({config.source_account_ref})

    def press():
        return service.create_manual_run(
            config.id,
            TriggerRequest(reason="合成", idempotency_key=f"wfs-{uuid4()}"),
            actor_ref="admin",
            request_id="r",
            account_refs=refs,
        )

    with pytest.raises(ApiError) as off:
        press()
    assert off.value.code == "SYNC_INTERFACE_DISABLED"
    interface.outbound_enabled = True
    config.is_enabled = True
    session.flush()
    run = session.get(IntegrationSyncRun, press().run_id)
    assert run is not None and (run.status, run.trigger_type) == ("queued", "manual")
    with pytest.raises(ApiError) as backfill:
        service.create_backfill_run(
            config.id,
            BackfillRequest(
                reason="合成",
                window_start=T0 - timedelta(days=2),
                window_end=T0 - timedelta(days=1),
            ),
            actor_ref="admin",
            request_id="r",
            account_refs=refs,
        )
    assert backfill.value.code == "WFS_REPORT_BACKFILL_NOT_SUPPORTED"


@pytest.mark.parametrize(("trigger", "planned"), [("schedule", 0), ("manual", 4)])
def test_manual_run_plans_before_one_am_and_records_who_pressed(
    session, trigger, planned, monkeypatch
):
    monkeypatch.setattr(
        "app.modules.wfs_fees.report_sync.backfill.full_pull_allowed", lambda *_: True
    )
    """定时等上海 01:00；手动（任务中心「立即同步」/ 页面「立即拉取」）不等，任务行记发起人。"""
    S.storage_bill(session, A, B)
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

    early = datetime(2026, 12, 12, 16, 30, tzinfo=UTC)  # 上海 12-13 00:30
    IntegrationCatalogService(session).bootstrap_walmart_wfs_fee_governance()
    interface = session.scalars(
        select(IntegrationInterface).where(
            IntegrationInterface.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
        )
    ).one()
    config = session.scalars(
        select(IntegrationSyncConfig).where(IntegrationSyncConfig.interface_id == interface.id)
    ).one()
    run = IntegrationSyncRun(
        config_id=config.id,
        interface_id=interface.id,
        provider="walmart",
        interface_key=WALMART_WFS_FEE_SYNC_SPEC.interface_key,
        source_account_ref=config.source_account_ref,
        trigger_type=trigger,
        status="running",
        idempotency_key=f"wfs-{uuid4()}",
        requested_by="u-fin" if trigger == "manual" else None,
        queued_at=early,
    )
    session.add(run)
    session.flush()
    sent: list[Any] = []
    handler = WalmartWfsFeeReportsHandler(
        session, store_codes=CODES, dispatch=sent.append, clock=lambda: early
    )
    handler._preflight = lambda run_, interface_: config  # type: ignore[method-assign]
    assert handler.execute(run, interface) == "succeeded"
    jobs = session.scalars(select(WalmartWfsReportJob)).all()
    assert len(jobs) == planned and run.records_seen == planned
    if planned:
        assert {(j.origin, j.requested_by) for j in jobs} == {("manual", "u-fin")}
        assert {j.report_type for j in jobs} == {SETTLEMENT, STORAGE}
        assert "等待截止日结束" in run.error_message
        for job in jobs:
            if job.report_type == SETTLEMENT:
                assert job.next_action_at == datetime(2026, 12, 13, tzinfo=UTC)
                assert all(item.job_id != job.id for item in sent)
                job.walmart_status = "SUBMIT_UNKNOWN"
        session.flush()
        assert handler._job_health(early, CODES)[1:] == (2, 0)


# ---------------------------------------------------------------- 线路（刘云龙终审 #427）


def test_paused_step_never_calls_walmart(session, settings):
    """刘云龙第 4 条：投递之后关了开关 / 店不在白名单 → 执行时一次沃尔玛都不调、不计失败。"""
    clock, walmart = Clock(T0), FakeWalmart()
    seen = []

    def gate(session_, store_code, store_id):
        seen.append(store_code)
        return "WFS_REPORT_PAUSED"

    job = _job(session)
    assert _tick(session, _ctx(settings, walmart, clock, gate=gate), clock) == ["paused"]
    assert walmart.calls == [] and seen == ["HK9901"]
    assert job.status == "queued" and job.remote_failures == 0
    assert job.error_code == "WFS_REPORT_PAUSED" and job.dispatch_token is None
    assert job.dispatched_at is None and job.next_action_at == T0 + steps.PAUSED_RETRY
    # 开关回来就照常
    clock.now = job.next_action_at
    assert _tick(session, _ctx(settings, walmart, clock, gate=lambda s, c, i: None), clock) == [
        "submitted"
    ]


def test_route_not_ready_is_not_counted_and_flagged_after_an_hour(session, settings):
    """导师回复 28：线路没就绪不计入 12 次失败；同一家店连续超过 1 小时，处理器标红。"""
    from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
        WalmartWfsFeeReportsHandler,
    )

    clock, walmart = Clock(T0), FakeWalmart()
    walmart.fail = "WFS_STORE_SERVER_SSH_FAILED"
    ctx = _ctx(settings, walmart, clock)
    job = _job(session)
    assert _tick(session, ctx, clock) == ["not_ready"]
    assert job.status == "queued" and job.remote_failures == 0
    assert job.error_code == "WFS_REPORT_ROUTE_SSH_FAILED"
    assert steps.not_ready_since(job) == T0
    assert job.next_action_at == T0 + steps.NOT_READY_RETRY
    handler = WalmartWfsFeeReportsHandler(session, clock=lambda: clock.now)
    assert handler._job_health(T0 + timedelta(minutes=30), {A: "HK9901"})[0] == []
    clock.now = job.next_action_at
    assert _tick(session, ctx, clock) == ["not_ready"]
    assert steps.not_ready_since(job) == T0  # 起始时间不动
    assert handler._job_health(T0 + timedelta(minutes=61), {A: "HK9901"})[0] == [
        "HK9901:WFS_REPORT_ROUTE_SSH_FAILED"
    ]
    # 线路恢复：照常下单，未就绪标记清掉
    walmart.fail = None
    clock.now = job.next_action_at
    assert _tick(session, ctx, clock) == ["submitted"]
    assert steps.not_ready_since(job) is None
    assert job.remote_failures == 0


def test_unknown_submit_outcome_lists_first_and_does_not_reorder_within_an_hour(session, settings):
    """设计 §5：下单交出去了没可信答复 → SUBMIT_UNKNOWN；一小时内不重下，列到了就复用。"""
    clock, walmart = Clock(T0), FakeWalmart()

    def no_reply(body):
        raise Coded("WFS_STORE_SERVER_NO_REPLY")

    walmart.post = no_reply
    ctx = _ctx(settings, walmart, clock)
    job = _job(session)
    assert _tick(session, ctx, clock) == ["remote_failure"]
    assert job.status == "queued" and job.walmart_status == steps.SUBMIT_UNKNOWN
    assert job.last_post_at == T0 and job.error_code == "WFS_REPORT_ROUTE_NO_REPLY"
    clock.now = job.next_action_at  # 5 分钟后：列不到，也不重下
    assert _tick(session, ctx, clock) == ["deferred_rate_window"]
    clock.now = job.next_action_at
    assert _tick(session, ctx, clock) == ["pending_review"]
    assert job.error_code == "WFS_REPORT_SUBMIT_PENDING_REVIEW"
    assert walmart.count("report_request_create") == 1
    walmart.requests = [_requested("r-late", OCT, "RECEIVED", T0)]
    clock.now = job.next_action_at
    assert _tick(session, ctx, clock) == ["reused"]
    assert job.request_id == "r-late" and walmart.count("report_request_create") == 1


@pytest.mark.parametrize(
    ("code", "outcome", "failures"),
    [
        ("WFS_STORE_TOKEN_UNAVAILABLE", "not_ready", 0),  # 线路没就绪：不计失败
        ("WFS_STORE_SERVER_SSH_FAILED", "not_ready", 0),
        ("WFS_EXEC_BODY_DENIED", "remote_failure", 1),  # 脚本联网前拒绝：计失败
    ],
)
def test_submit_not_sent_restores_the_post_mark_and_is_not_unknown(
    session, settings, code, outcome, failures
):
    """导师回复 33：列请求成功、下单这一步才「一定没发出」。

    → 还原 last_post_at、不记 SUBMIT_UNKNOWN；只有交出后没可信答复才走 SUBMIT_UNKNOWN。
    """
    clock, walmart = Clock(T0), FakeWalmart()

    def not_sent(body):
        raise Coded(code)

    walmart.post = not_sent
    ctx = _ctx(settings, walmart, clock)
    job = _job(session)
    assert _tick(session, ctx, clock) == [outcome]
    assert walmart.count("report_requests_list") == 1
    assert walmart.count("report_request_create") == 1
    assert job.status == "queued" and job.remote_failures == failures
    assert job.walmart_status != steps.SUBMIT_UNKNOWN
    assert job.last_post_at is None and job.submit_attempts == 0
    # 线路恢复：下一轮马上下单，不用白等一小时
    walmart.post = lambda body: _Result(200, {"requestId": "r-ok", "requestStatus": "RECEIVED"})
    clock.now = job.next_action_at
    assert _tick(session, ctx, clock) == ["submitted"]
    assert job.request_id == "r-ok" and job.last_post_at == clock.now


def test_claim_only_takes_stores_that_may_run(session):
    _job(session, store=A)
    other = _job(session, STORAGE, store=B)
    claimed = steps.claim_due(session, T0, max_steps=5, store_ids=frozenset({A}))
    assert [c.job_id for c in claimed] != [] and other.id not in [c.job_id for c in claimed]
    assert other.dispatch_token is None


def test_submit_soft_timeout_keeps_uncertain_intent_and_never_resends(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()

    def timed_out(body):
        raise SoftTimeout

    walmart.post = timed_out
    ctx = _ctx(settings, walmart, clock)
    job = _job(session)
    assert _tick(session, ctx, clock) == ["remote_failure"]
    assert job.walmart_status == steps.SUBMIT_UNKNOWN
    assert job.last_post_at == T0
    clock.now = T0 + timedelta(hours=2)
    assert _tick(session, ctx, clock) == ["pending_review"]
    assert walmart.count("report_request_create") == 1


def test_storage_generation_retry(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    ctx = _ctx(settings, walmart, clock)
    submitted = T0 - timedelta(minutes=59)
    job = _job(
        session,
        STORAGE,
        status="submitted",
        request_id="old",
        submitted_at=submitted,
        last_post_at=submitted,
        submit_attempts=1,
    )
    walmart.status = lambda rid: _Result(200, {"requestStatus": "INPROGRESS"})
    assert _tick(session, ctx, clock) == ["pending"]
    clock.now = T0 + timedelta(minutes=1)
    assert job.next_action_at == clock.now
    old_key = steps.receipt.reference(job)
    assert _tick(session, ctx, clock) == ["generation_retry"]
    assert job.status == "queued" and job.error_code == "WFS_REPORT_NOT_GENERATED"
    assert steps.receipt.reference(job) != old_key
    walmart.requests = [_requested("old", OCT, "READY", submitted)]
    assert _tick(session, ctx, clock) == ["submitted"]
    assert job.request_id == "r-new" and job.submit_attempts == 2
    assert walmart.count("report_request_create") == 1
    clock.now += timedelta(minutes=61)
    walmart.status = lambda rid: _Result(200, {"requestStatus": "READY"})
    assert _tick(session, ctx, clock) == ["ready"]
    assert steps.step_of(job) == steps.STEP_DOWNLOAD


def test_storage_retry_exhausted(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    walmart.status = lambda rid: _Result(200, {"requestStatus": "RECEIVED"})
    job = _job(
        session,
        STORAGE,
        status="submitted",
        request_id="last",
        submitted_at=T0 - timedelta(hours=1),
        submit_attempts=3,
    )
    assert _tick(session, _ctx(settings, walmart, clock), clock) == ["failed"]
    assert job.error_code == "WFS_REPORT_NOT_GENERATED"
    assert walmart.count("report_request_create") == 0


def _not_enrolled():
    return _Result(
        400,
        provider_error={
            "errors": [
                {
                    "severity": "ERROR",
                    "category": "Authorization",
                    "description": "Seller is not enrolled in this program. Please enroll.",
                }
            ]
        },
    )


def test_review_weekly_recheck_from_real_response_until_recovery(session, settings):
    clock, walmart = Clock(T0), FakeWalmart()
    ctx = _ctx(settings, walmart, clock)
    job = _job(
        session,
        REVIEW_ACCELERATOR,
        created_at=T0 - timedelta(days=70),
        remote_failures=2,
        error_code="WFS_REPORT_HTTP_400",
    )

    def respond(*args):
        clock.now += timedelta(seconds=37)
        return _not_enrolled()

    walmart.review = respond
    for attempt in (1, 2):
        assert _tick(session, ctx, clock, job_ids=[job.id]) == ["empty"]
        assert job.status == "empty"
        assert job.error_code == "WFS_REVIEW_SELLER_NOT_ENROLLED"
        assert job.finished_at == clock() and job.dispatch_token is None
        assert not job.warnings and job.remote_failures == (2 if attempt == 1 else 0)
        assert not session.scalars(select(ReviewAcceleratorSnapshot)).all()
        due = clock() + timedelta(hours=168)

        def planned(fn, at):
            return [
                j
                for j in fn(session, at, {A: CODES[A]}, review_accelerator_enabled=True)
                if j.report_type == REVIEW_ACCELERATOR
            ]

        for early in (due - timedelta(minutes=5), due - timedelta(microseconds=1)):
            assert not planned(preview, early)
            assert not planned(schedule, early)
            assert not _tick(session, ctx, Clock(early), job_ids=[job.id])
        assert len(walmart.calls) == attempt
        clock.now = due
        expected = planned(preview, due)
        assert len(expected) == 1 and planned(schedule, due) == expected
        assert not planned(schedule, due)
        job = session.scalars(
            select(WalmartWfsReportJob).where(
                WalmartWfsReportJob.report_type == REVIEW_ACCELERATOR,
                WalmartWfsReportJob.status == "queued",
            )
        ).one()
    walmart.review = lambda *args: _Result(
        200, {"items": [{"itemId": "sample", "reviewsCollected": 8}]}
    )
    assert _tick(session, ctx, clock, job_ids=[job.id]) == ["imported"]
    assert session.scalars(select(ReviewAcceleratorSnapshot)).one().reviews_collected == 8
    assert job.error_code is None and len(walmart.calls) == 3


@pytest.mark.parametrize("scenario", ["empty", "page", "status", "plain", "limit", "timeout"])
def test_review_preserves_other_paths(session, settings, scenario):
    clock, walmart = Clock(T0), FakeWalmart()
    job = _job(session, REVIEW_ACCELERATOR, error_code="WFS_REPORT_HTTP_400")
    ctx = _ctx(settings, walmart, clock, review_statuses=("ENROLLED", "COMPLETE"))

    def respond(status, scroll, body):
        if scenario == "timeout":
            raise SoftTimeout()
        if scenario == "limit":
            return _Result(429)
        if scenario == "plain":
            return _Result(400)
        if scenario == "empty":
            return _Result(200, {"items": []})
        if scroll != "*" or status == "COMPLETE":
            return _not_enrolled()
        return _Result(
            200,
            {"items": [{"itemId": "partial"}], "nextScrollId": "n" if scenario == "page" else None},
        )

    walmart.review = respond
    outcome = _tick(session, ctx, clock)
    assert not session.scalars(select(ReviewAcceleratorSnapshot)).all()
    if scenario == "empty":
        assert outcome == ["empty"] and job.error_code is None
    elif scenario == "limit":
        assert outcome == ["rate_limited"] and job.next_action_at == T0 + steps.RATE_WAIT
    else:
        assert outcome == ["remote_failure"] and job.status == "queued"
        assert job.remote_failures == 1
        assert job.error_code == (
            "WFS_REPORT_STEP_TIMEOUT" if scenario == "timeout" else "WFS_REPORT_HTTP_400"
        )
