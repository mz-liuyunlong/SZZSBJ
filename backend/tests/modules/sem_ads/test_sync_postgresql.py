"""SEM 同步：取数写库（sem_ads.sync）+ 任务中心处理器（合成数据，假沃尔玛接口，不连真实接口）。

PostgreSQL 部分没配测试库时跳过。
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.integrations.walmart.gateway import WalmartGateway
from app.modules.integration_sync.catalog import IntegrationCatalogService
from app.modules.integration_sync.execution import SEM_LOCK_LEASE_DURATION, SyncRunExecutionService
from app.modules.integration_sync.handlers import walmart_sem_sync as handler_module
from app.modules.integration_sync.handlers.walmart_sem_sync import WalmartSemSyncHandler
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncLock,
    IntegrationSyncRun,
    IntegrationSyncRunWorkItem,
)
from app.modules.integration_sync.product_info_runner import ProductInfoOneTimeRunError
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.walmart_sem_catalog import (
    WALMART_SEM_PROVIDER,
    WALMART_SEM_SOURCE_REF,
    WALMART_SEM_SYNC_SPEC,
)
from app.modules.sem_ads import parsing as p
from app.modules.sem_ads import sync
from app.modules.sem_ads.models import (
    WalmartSemBillingRecord,
    WalmartSemPerformanceDaily,
    WalmartSemReportRequest,
)

STORE_A = "900000000000000001"
STORE_B = "900000000000000002"
CODES = {STORE_A: "SYN01", STORE_B: "SYN02"}
NOW = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
YESTERDAY = date(2026, 11, 30)
ROLLING_START = YESTERDAY - timedelta(days=handler_module.ROLLING_DAYS - 1)
HEADER = (
    "Date,Campaign ID,Campaign Name,SKU,Item ID,Impressions,Clicks,"
    "Average Click-Through Rate (CTR),Ad Spend,Sales,ROAS"
)


@dataclass
class Result:
    status_code: int
    data: Any = None
    zip_bytes: bytes | None = None


def billing_item(invoice: str, day: str, amount: str) -> dict:
    return {
        "invoiceDate": invoice,
        "billingDateFrom": f"{day}T00:00",
        "billingDateTo": f"{day}T00:00",
        "status": "SUCCESS",
        "amount": float(amount),
        "currency": "USD",
        "paymentMode": "SETTLEMENT",
    }


def report_zip(lines: list[str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SemPerformanceReport_SYN.csv", "\n".join([HEADER, *lines]) + "\n")
    return buffer.getvalue()


class GatewayRejected(RuntimeError):
    """和网关同名：error_code 按类名认稳定码。"""


class FakeWalmart:
    """按店给扣费记录（全部历史，按 limit 分页）、报表请求号 / 状态 / ZIP；记录每次调用。

    status 的值可以是一个列表：每查一次弹出一个，最后一个一直保留。"""

    def __init__(self) -> None:
        self.billing: dict[str, list[dict] | int] = {}
        self.page_size = 200
        self.request_ids: dict[str, list[str]] = {}
        self.submit_status: dict[str, int] = {}
        self.status: dict[str, list[str]] = {}
        self.zips: dict[str, bytes] = {}
        # (店铺, 路径) → 依次先返回的临时故障：整数 = 这个 HTTP 码，"GATEWAY" = 网关没答复
        self.fail_first: dict[tuple[str, str], list[int | str]] = {}
        self.calls: list[tuple[str, str, str, Any, Any, str]] = []

    def __call__(
        self,
        store_code: str,
        method: str,
        path: str,
        *,
        query: dict | None,
        body: Any,
        response_kind: str,
    ) -> Result:
        self.calls.append((store_code, method, path, query, body, response_kind))
        queue = self.fail_first.get((store_code, path))
        if queue:
            failure = queue.pop(0)
            if failure == "GATEWAY":
                raise GatewayRejected(sync.GATEWAY_UNAVAILABLE)
            return Result(int(failure), {"error": "synthetic"})
        if path == p.BILLING_PATH:
            assert method == "POST" and response_kind == "json"
            rows = self.billing.get(store_code, [])
            if isinstance(rows, int):
                return Result(rows, {"error": "synthetic"})
            page_no = body["page"]["offset"]
            size = min(body["page"]["limit"], self.page_size)
            chunk = rows[page_no * size : (page_no + 1) * size]
            data: dict[str, Any] = {
                "pagination": {
                    "pageNo": page_no,
                    "pageSize": size,
                    "totalCount": len(rows),
                    "totalPages": max(1, -(-len(rows) // size)),
                }
            }
            if chunk:
                data["data"] = chunk
            return Result(200, data)
        if path == p.REPORT_REQUEST_PATH:
            assert method == "POST" and query == p.REPORT_QUERY
            assert body["rowFilters"][0]["columnName"] == "Date"
            if store_code in self.submit_status:
                return Result(self.submit_status[store_code], {"error": "synthetic"})
            queue = self.request_ids.get(store_code) or []
            if not queue:
                return Result(429, {"error": "threshold"})
            return Result(200, {"requestId": queue.pop(0), "requestStatus": "RECEIVED"})
        if path.startswith(p.REPORT_REQUEST_PATH + "/"):
            request_id = path.rsplit("/", 1)[1]
            states = self.status.get(request_id, ["RECEIVED"])
            state = states.pop(0) if len(states) > 1 else states[0]
            if state.startswith("HTTP"):
                return Result(int(state[4:]), {"error": "synthetic"})
            return Result(200, {"requestId": request_id, "requestStatus": state})
        if path == p.REPORT_DOWNLOAD_PATH:
            assert response_kind == "zip"
            return Result(200, None, zip_bytes=self.zips[query["requestId"]])
        raise AssertionError(path)

    def paths(self, store_code: str) -> list[str]:
        return [c[2] for c in self.calls if c[0] == store_code]

    def report_bodies(self, store_code: str) -> list[dict]:
        return [c[4] for c in self.calls if c[0] == store_code and c[2] == p.REPORT_REQUEST_PATH]


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.sleeps = 0

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += timedelta(seconds=seconds)


# --------------------------------------------------------------------------- 纯函数


def test_only_four_paths_are_allowed() -> None:
    assert sync.path_allowed(p.BILLING_PATH)
    assert sync.path_allowed(p.REPORT_REQUEST_PATH)
    assert sync.path_allowed(p.REPORT_DOWNLOAD_PATH)
    assert sync.path_allowed(p.REPORT_REQUEST_PATH + "/01a2-b3c4")
    assert not sync.path_allowed(p.REPORT_REQUEST_PATH + "/../x")
    assert not sync.path_allowed("/v3/advertising/sem/campaigns")

    def walmart(*args: Any, **kwargs: Any) -> Result:
        raise AssertionError("must not be called")

    with pytest.raises(sync.SemSyncError, match="WALMART_SEM_PATH_NOT_ALLOWED"):
        sync.call(walmart, "SYN01", "POST", "/v3/advertising/sem/campaigns")


def test_rate_limit_and_http_errors_become_stable_codes() -> None:
    def limited(*args: Any, **kwargs: Any) -> Result:
        return Result(429, {"error": "x"})

    def broken(*args: Any, **kwargs: Any) -> Result:
        return Result(520, {"error": "x"})

    with pytest.raises(sync.SemSyncError, match="WALMART_SEM_RATE_LIMITED"):
        sync.call(limited, "SYN01", "POST", p.BILLING_PATH)
    with pytest.raises(sync.SemSyncError, match="WALMART_SEM_HTTP_520"):
        sync.call(broken, "SYN01", "POST", p.BILLING_PATH)


def test_error_code_keeps_only_stable_codes() -> None:
    class GatewayRejected(RuntimeError):
        pass

    assert sync.error_code(GatewayRejected("WALMART_GATEWAY_REJECTED")) == (
        "WALMART_GATEWAY_REJECTED"
    )
    assert sync.error_code(p.SemParseError("WALMART_SEM_REPORT_ROW_INVALID")) == (
        "WALMART_SEM_REPORT_ROW_INVALID"
    )
    assert sync.error_code(ValueError("secret text")) == "ValueError"


class Sequence:
    """依次返回 / 抛出给定的结果，记下调用次数。"""

    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.count = 0

    def __call__(self, *args: Any, **kwargs: Any) -> Result:
        self.count += 1
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def recorder() -> tuple[sync.Retry, list[float], list[int]]:
    slept: list[float] = []
    beats: list[int] = []
    retry = sync.Retry(sleep=slept.append, beat=lambda: beats.append(1))
    return retry, slept, beats


def test_transient_failures_on_read_calls_are_retried_then_succeed() -> None:
    walmart = Sequence(
        Result(520, {"error": "x"}),
        GatewayRejected(sync.GATEWAY_UNAVAILABLE),
        Result(200, {"ok": True}),
    )
    retry, slept, beats = recorder()
    result = sync.call(walmart, "SYN01", "POST", p.BILLING_PATH, retry=retry)
    assert (result.status_code, walmart.count) == (200, 3)
    assert slept == list(sync.RETRY_WAITS) and len(beats) == 2


def test_retry_gives_up_after_two_more_tries_with_the_last_error() -> None:
    retry, slept, _ = recorder()
    walmart = Sequence(Result(503, {"error": "x"}))
    with pytest.raises(sync.SemSyncError, match="WALMART_SEM_HTTP_503"):
        sync.call(walmart, "SYN01", "GET", p.REPORT_DOWNLOAD_PATH, retry=retry)
    assert walmart.count == 3 and len(slept) == 2
    gateway = Sequence(GatewayRejected(sync.GATEWAY_UNAVAILABLE))
    with pytest.raises(GatewayRejected, match=sync.GATEWAY_UNAVAILABLE):
        sync.call(gateway, "SYN01", "GET", p.REPORT_REQUEST_PATH + "/req-1", retry=retry)
    assert gateway.count == 3


@pytest.mark.parametrize(
    ("path", "outcome"),
    [
        (p.REPORT_REQUEST_PATH, Result(520, {"error": "x"})),  # 提交报表：可能已建，不重发
        (p.REPORT_REQUEST_PATH, GatewayRejected(sync.GATEWAY_UNAVAILABLE)),
        (p.BILLING_PATH, Result(429, {"error": "x"})),  # 限流：马上再发没用
        (p.BILLING_PATH, Result(404, {"error": "x"})),
        (p.BILLING_PATH, GatewayRejected("WALMART_GATEWAY_REJECTED")),
    ],
)
def test_submit_rate_limit_and_non_transient_errors_are_not_retried(
    path: str, outcome: Any
) -> None:
    retry, slept, _ = recorder()
    walmart = Sequence(outcome, Result(200, {"ok": True}))
    with pytest.raises((sync.SemSyncError, GatewayRejected)):
        sync.call(walmart, "SYN01", "POST", path, retry=retry)
    assert walmart.count == 1 and slept == []


def test_without_retry_a_transient_error_fails_at_once() -> None:
    walmart = Sequence(Result(520, {"error": "x"}), Result(200, {"ok": True}))
    with pytest.raises(sync.SemSyncError, match="WALMART_SEM_HTTP_520"):
        sync.call(walmart, "SYN01", "POST", p.BILLING_PATH)
    assert walmart.count == 1


def test_lease_lost_before_a_retry_stops_without_resending() -> None:
    def lost() -> None:
        raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")

    slept: list[float] = []
    walmart = Sequence(Result(502, {"error": "x"}), Result(200, {"ok": True}))
    with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
        sync.call(
            walmart,
            "SYN01",
            "POST",
            p.BILLING_PATH,
            retry=sync.Retry(sleep=slept.append, beat=lost),
        )
    assert walmart.count == 1 and slept == []


def _protected_adapter(gateway: Mock) -> sync.ProtectedSemCall:
    gateway.stores = frozenset({"SYN01"})
    factory = Mock()
    factory.return_value.__enter__ = Mock()
    factory.return_value.__exit__ = Mock(return_value=False)
    factory.return_value.__enter__.return_value.scalar.return_value = None
    return sync.ProtectedSemCall(cast(WalmartGateway, gateway), factory)


def test_protected_sem_requires_task_heartbeat() -> None:
    gateway = Mock()
    adapter = _protected_adapter(gateway)
    with pytest.raises(sync.SemSyncError, match="WALMART_SEM_TASK_LEASE_REQUIRED"):
        adapter("SYN01", "POST", p.BILLING_PATH, body=p.billing_body(0))
    gateway.call.assert_not_called()


@pytest.mark.parametrize("lose_before_dispatch", [True, False])
def test_protected_sem_lease_loss_prevents_dispatch_or_retry(
    lose_before_dispatch: bool,
) -> None:
    gateway = Mock()
    gateway.call.return_value = Result(503, {})
    adapter = _protected_adapter(gateway)
    beats = 0

    def heartbeat() -> None:
        nonlocal beats
        beats += 1
        if beats == (1 if lose_before_dispatch else 2):
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")

    adapter.bind_heartbeat(heartbeat)
    slept: list[float] = []
    with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
        sync.call(
            adapter,
            "SYN01",
            "POST",
            p.BILLING_PATH,
            body=p.billing_body(0),
            retry=sync.Retry(sleep=slept.append),
        )
    assert gateway.call.call_count == (0 if lose_before_dispatch else 1)
    assert slept == []


def test_report_body_is_a_date_range_filter() -> None:
    assert p.report_body(date(2026, 4, 1), date(2026, 10, 28)) == {
        "rowFilters": [
            {"type": "rangeFilter", "columnName": "Date", "from": "2026-04-01", "to": "2026-10-28"}
        ]
    }


# --------------------------------------------------------------------------- PostgreSQL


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


def make_run(
    session: Session,
    trigger: str = "schedule",
    *,
    enabled: bool = True,
    window: tuple[datetime, datetime] | None = None,
    status: str = "running",
) -> tuple[IntegrationSyncRun, IntegrationInterface]:
    """默认造一条已在 running 的运行（执行层拿到租约后才调处理器）。"""
    IntegrationCatalogService(session).bootstrap_walmart_sem_governance()
    repository = IntegrationSyncRepository(session)
    interface = repository.get_interface_by_key(
        WALMART_SEM_PROVIDER, WALMART_SEM_SYNC_SPEC.interface_key
    )
    assert interface is not None
    config = repository.get_config_by_scope(interface.id, WALMART_SEM_SOURCE_REF)
    assert config is not None
    config.is_enabled = enabled
    run = IntegrationSyncRun(
        config_id=config.id,
        interface_id=interface.id,
        provider=WALMART_SEM_PROVIDER,
        interface_key=WALMART_SEM_SYNC_SPEC.interface_key,
        source_account_ref=WALMART_SEM_SOURCE_REF,
        trigger_type=trigger,
        status=status,
        started_at=NOW if status == "running" else None,
        idempotency_key=f"test:{uuid4()}",
        requested_by="test",
        request_id="req",
        reason="test",
        window_start=window[0] if window else None,
        window_end=window[1] if window else None,
        queued_at=NOW,
        work_items_total=0,
        work_items_succeeded=0,
        work_items_failed=0,
        records_seen=0,
        records_written=0,
    )
    session.add(run)
    session.flush()
    return run, interface


def execute(
    session: Session,
    fake: FakeWalmart,
    clock: Clock,
    *,
    trigger: str = "schedule",
    stores: dict[str, str] | None = None,
    window: tuple[datetime, datetime] | None = None,
    wait: timedelta = timedelta(minutes=5),
) -> tuple[IntegrationSyncRun, Any]:
    run, interface = make_run(session, trigger, window=window)
    handler = WalmartSemSyncHandler(
        session,
        walmart=fake,
        store_codes=stores or CODES,
        clock=clock,
        sleep=clock.sleep,
        poll_seconds=60,
        report_wait=wait,
    )
    result = handler.execute(run, interface)
    return run, result


def work_items(session: Session, run: IntegrationSyncRun) -> dict[str, IntegrationSyncRunWorkItem]:
    items = session.scalars(
        select(IntegrationSyncRunWorkItem).where(IntegrationSyncRunWorkItem.run_id == run.id)
    )
    return {w.scope_key: w for w in items}


def billing_rows(session: Session, store: str = STORE_A) -> list[WalmartSemBillingRecord]:
    return list(
        session.scalars(
            select(WalmartSemBillingRecord)
            .where(WalmartSemBillingRecord.store_id == store)
            .order_by(WalmartSemBillingRecord.invoice_at)
        )
    )


def perf_rows(session: Session, store: str = STORE_A) -> list[WalmartSemPerformanceDaily]:
    return list(
        session.scalars(
            select(WalmartSemPerformanceDaily)
            .where(WalmartSemPerformanceDaily.store_id == store)
            .order_by(WalmartSemPerformanceDaily.report_date, WalmartSemPerformanceDaily.item_id)
        )
    )


def requests(session: Session) -> dict[str, WalmartSemReportRequest]:
    return {r.request_id: r for r in session.scalars(select(WalmartSemReportRequest))}


def test_bootstrap_is_idempotent_and_starts_disabled(session: Session) -> None:
    catalog = IntegrationCatalogService(session)
    assert catalog.bootstrap_walmart_sem_governance() == ("created", "created", "created")
    assert catalog.bootstrap_walmart_sem_governance()[2] == "unchanged"
    repository = IntegrationSyncRepository(session)
    interface = repository.get_interface_by_key(
        WALMART_SEM_PROVIDER, WALMART_SEM_SYNC_SPEC.interface_key
    )
    assert interface is not None and interface.outbound_enabled
    config = repository.get_config_by_scope(interface.id, WALMART_SEM_SOURCE_REF)
    assert config is not None
    assert not config.is_enabled and not config.schedule_enabled
    assert config.schedule_cron is None


def test_disabled_config_fails_without_calling_walmart(session: Session) -> None:
    run, interface = make_run(session, enabled=False)

    def walmart(*args: Any, **kwargs: Any) -> Result:
        raise AssertionError("must not be called")

    result = WalmartSemSyncHandler(session, walmart=walmart, store_codes=CODES).execute(
        run, interface
    )
    assert (result.status, run.status, run.error_code) == (
        "failed",
        "failed",
        "WALMART_SEM_CONFIG_DISABLED",
    )


def test_billing_pages_through_history_and_splits_refunds(session: Session) -> None:
    fake = FakeWalmart()
    fake.page_size = 2
    fake.billing["SYN01"] = [
        billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-10.00"),
        billing_item("2026-11-29T10:18:20.487", "2026-11-29", "2.50"),
        billing_item("2026-11-29T08:30:00.000", "2026-11-27", "-9.00"),
    ]
    fake.request_ids = {"SYN01": ["req-a"], "SYN02": ["req-b"]}
    fake.status = {"req-a": ["READY"], "req-b": ["READY"]}
    fake.zips = {"req-a": report_zip([]), "req-b": report_zip([])}
    run, result = execute(session, fake, Clock(NOW))
    bodies = [c[4] for c in fake.calls if c[0] == "SYN01" and c[2] == p.BILLING_PATH]
    assert [b["page"]["offset"] for b in bodies] == [0, 1]
    rows = billing_rows(session)
    assert [(r.kind, r.amount) for r in rows] == [
        ("charge", Decimal("-9.0000")),
        ("refund", Decimal("2.5000")),
        ("charge", Decimal("-10.0000")),
    ]
    assert rows[2].invoice_date == date(2026, 11, 30)
    assert rows[2].billing_date_from == date(2026, 11, 28)
    assert result.status == "succeeded" and run.status == "succeeded"
    items = work_items(session, run)
    assert set(items) == {"SYN01:billing", "SYN01:report", "SYN02:billing", "SYN02:report"}
    assert items["SYN01:billing"].response_count == 3
    assert run.work_items_total == 4 and run.work_items_succeeded == 4


def test_billing_missing_rows_are_marked_only_when_complete(session: Session) -> None:
    fake = FakeWalmart()
    fake.billing["SYN01"] = [
        billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-10.00"),
        billing_item("2026-11-29T08:30:00.000", "2026-11-27", "-9.00"),
    ]
    later = NOW + timedelta(hours=8)
    sync.write_billing(
        session,
        store_id=STORE_A,
        store_code="SYN01",
        rows=sync.fetch_billing(fake, "SYN01").rows,
        complete=True,
        now=NOW,
    )
    # 一行金额变了，一行不再返回；没拉齐时不标缺失
    fake.billing["SYN01"] = [billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-11.00")]
    fetched = sync.fetch_billing(fake, "SYN01")
    rows, complete = fetched.rows, fetched.complete
    counts = sync.write_billing(
        session, store_id=STORE_A, store_code="SYN01", rows=rows, complete=False, now=later
    )
    assert (counts.updated, counts.missing) == (1, 0)
    assert billing_rows(session)[0].missing_since is None
    counts = sync.write_billing(
        session, store_id=STORE_A, store_code="SYN01", rows=rows, complete=complete, now=later
    )
    assert complete and counts.missing == 1
    old, new = billing_rows(session)
    assert old.missing_since == later
    assert new.amount == Decimal("-11.0000") and new.missing_since is None


def test_paging_mismatch_is_refused(session: Session) -> None:
    def ignores_paging(*args: Any, **kwargs: Any) -> Result:
        data = {"pagination": {"pageNo": 0, "pageSize": 10, "totalCount": 30, "totalPages": 3}}
        data["data"] = [
            billing_item(f"2026-11-0{i + 1}T08:00:00", "2026-11-01", "-1") for i in range(3)
        ]
        return Result(200, data)

    with pytest.raises(sync.SemSyncError, match="WALMART_SEM_BILLING_PAGING_MISMATCH"):
        sync.fetch_billing(ignores_paging, "SYN01")


def test_report_submitted_polled_and_downloaded_in_one_run(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a"]}
    fake.status = {"req-a": ["RECEIVED", "INPROGRESS", "READY"]}
    fake.zips["req-a"] = report_zip(
        [
            "2026-11-01,9001,syn-a,SYN-SKU-1,90000001,100,2,0.02,1.25,5.00,4.0",
            "2026-11-02,9001,syn-a,SYN-SKU-1,90000001,50,1,0.02,0.75,0,0",
        ]
    )
    clock = Clock(NOW)
    run, _ = execute(session, fake, clock, stores={STORE_A: "SYN01"})
    assert fake.report_bodies("SYN01") == [p.report_body(ROLLING_START, YESTERDAY)]
    assert clock.sleeps == 2
    assert [(r.report_date, r.ad_spend) for r in perf_rows(session)] == [
        (date(2026, 11, 1), Decimal("1.2500")),
        (date(2026, 11, 2), Decimal("0.7500")),
    ]
    request = requests(session)["req-a"]
    assert (request.status, request.row_count) == ("downloaded", 2)
    assert (request.data_start_date, request.data_end_date) == (ROLLING_START, YESTERDAY)
    item = work_items(session, run)["SYN01:report"]
    assert (item.status, item.response_count, item.provider_message) == ("succeeded", 2, None)
    assert run.status == "succeeded"


def test_one_off_gateway_and_5xx_failures_are_retried_inside_the_step(session: Session) -> None:
    """12-12～12-13 那种一次性故障：这一步里重试成功，运行记成功（2026-12-14）。"""
    fake = FakeWalmart()
    fake.billing["SYN01"] = [billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-1.00")]
    fake.fail_first[("SYN01", p.BILLING_PATH)] = ["GATEWAY", 520]
    fake.request_ids = {"SYN01": ["req-a"]}
    fake.status = {"req-a": ["HTTP502", "READY"]}
    fake.zips["req-a"] = report_zip(["2026-11-01,9001,a,S,90000001,1,0,,1.00,0,"])
    fake.fail_first[("SYN01", p.REPORT_DOWNLOAD_PATH)] = [503]
    beats = {"n": 0}

    def heartbeat() -> None:
        beats["n"] += 1

    clock = Clock(NOW)
    run, interface = make_run(session)
    handler = WalmartSemSyncHandler(
        session,
        walmart=fake,
        store_codes={STORE_A: "SYN01"},
        heartbeat=heartbeat,
        clock=clock,
        sleep=clock.sleep,
        poll_seconds=60,
        report_wait=timedelta(minutes=5),
    )
    result = handler.execute(run, interface)
    items = work_items(session, run)
    assert (run.status, result.failed) == ("succeeded", [])
    assert items["SYN01:billing"].status == items["SYN01:report"].status == "succeeded"
    assert fake.paths("SYN01").count(p.BILLING_PATH) == 3
    assert fake.paths("SYN01").count(p.REPORT_DOWNLOAD_PATH) == 2
    assert len(fake.report_bodies("SYN01")) == 1  # 提交只发一次
    assert clock.sleeps == 4  # 扣费 2 次、查状态 1 次、下载 1 次重试等待
    assert beats["n"] >= 4
    assert len(billing_rows(session)) == 1 and len(perf_rows(session)) == 1


def test_persistent_gateway_failure_still_fails_the_step_and_the_run(session: Session) -> None:
    fake = FakeWalmart()
    fake.billing["SYN01"] = [billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-1.00")]
    fake.fail_first[("SYN01", p.BILLING_PATH)] = ["GATEWAY", "GATEWAY", "GATEWAY"]
    fake.request_ids = {"SYN01": ["req-a"]}
    run, result = execute(session, fake, Clock(NOW), stores={STORE_A: "SYN01"}, wait=timedelta(0))
    items = work_items(session, run)
    assert items["SYN01:billing"].error_code == sync.GATEWAY_UNAVAILABLE
    assert fake.paths("SYN01").count(p.BILLING_PATH) == 3
    assert (run.status, run.error_code) == ("failed", "WALMART_SEM_STORES_FAILED")
    assert result.failed == ["SYN01:billing:WALMART_GATEWAY_UNAVAILABLE"]
    assert billing_rows(session) == []


def test_lease_lost_while_retrying_stops_the_run(session: Session) -> None:
    fake = FakeWalmart()
    fake.fail_first[("SYN01", p.BILLING_PATH)] = [520]
    calls = {"n": 0}

    def heartbeat() -> None:
        calls["n"] += 1
        if calls["n"] == 2:  # 第 1 次：第一家店开始前；第 2 次：重试前
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")

    run, interface = make_run(session)
    clock = Clock(NOW)
    handler = WalmartSemSyncHandler(
        session,
        walmart=fake,
        store_codes={STORE_A: "SYN01"},
        heartbeat=heartbeat,
        clock=clock,
        sleep=clock.sleep,
        report_wait=timedelta(0),
    )
    with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
        handler.execute(run, interface)
    assert fake.paths("SYN01") == [p.BILLING_PATH]
    assert run.status == "running"
    assert work_items(session, run)["SYN01:billing"].status == "running"


def test_report_not_ready_is_carried_to_the_next_run(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a", "req-b"]}
    fake.status = {"req-a": ["INPROGRESS"], "req-b": ["INPROGRESS"]}
    clock = Clock(NOW)
    run, _ = execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(minutes=3))
    item = work_items(session, run)["SYN01:report"]
    assert (item.status, item.provider_message) == ("succeeded", handler_module.NOTE_PENDING)
    assert requests(session)["req-a"].status == "submitted"
    # 下一次运行：先下载上次的请求，再提交这次的新请求
    fake.status["req-a"] = ["READY"]
    fake.zips["req-a"] = report_zip(["2026-11-03,9001,a,S,90000001,1,0,,1.00,0,"])
    clock.now += timedelta(hours=2)
    run2, _ = execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(0))
    assert len(fake.report_bodies("SYN01")) == 2
    state = requests(session)
    assert (state["req-a"].status, state["req-b"].status) == ("downloaded", "submitted")
    items = work_items(session, run2)
    assert items["SYN01:report_carry"].response_count == 1
    assert items["SYN01:report"].provider_message == handler_module.NOTE_PENDING
    assert len(perf_rows(session)) == 1 and run2.status == "succeeded"


def test_recent_submission_is_not_repeated_within_an_hour(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a", "req-b"]}
    fake.status = {"req-a": ["READY"]}
    fake.zips["req-a"] = report_zip([])
    clock = Clock(NOW)
    execute(session, fake, clock, stores={STORE_A: "SYN01"})
    clock.now += timedelta(minutes=30)
    run, _ = execute(session, fake, clock, stores={STORE_A: "SYN01"}, trigger="manual")
    item = work_items(session, run)["SYN01:report"]
    assert (item.status, item.provider_message) == ("succeeded", handler_module.NOTE_RATE)
    assert len(fake.report_bodies("SYN01")) == 1


def test_window_replaces_rows_inside_the_requested_range_only(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-1", "req-2"]}
    fake.status = {"req-1": ["READY"], "req-2": ["READY"]}
    old = date(2026, 10, 20)
    fake.zips["req-1"] = report_zip(
        [
            f"{old.isoformat()},9001,syn-a,SYN-SKU-1,90000001,1,0,,1.00,0,",
            "2026-11-01,9001,syn-a,SYN-SKU-1,90000001,1,0,,1.00,0,",
            "2026-11-01,9002,syn-b,SYN-SKU-2,90000002,1,0,,2.00,0,",
        ]
    )
    clock = Clock(NOW)
    window = (datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 11, 30, tzinfo=UTC))
    execute(session, fake, clock, stores={STORE_A: "SYN01"}, trigger="backfill", window=window)
    assert fake.report_bodies("SYN01")[0] == p.report_body(date(2026, 10, 1), YESTERDAY)
    # 第二次是普通定时：最近 35 天（不含 10-20）
    fake.zips["req-2"] = report_zip(
        [
            "2026-11-01,9001,syn-a,SYN-SKU-1,90000001,1,0,,1.50,0,",
            "2026-11-02,9001,syn-a,SYN-SKU-1,90000001,1,0,,3.00,0,",
        ]
    )
    clock.now += timedelta(hours=8)
    run, _ = execute(session, fake, clock, stores={STORE_A: "SYN01"})
    state = {
        (r.report_date, r.campaign_id): (r.ad_spend, r.missing_since) for r in perf_rows(session)
    }
    assert state[(old, "9001")] == (Decimal("1.0000"), None)
    assert state[(date(2026, 11, 1), "9001")] == (Decimal("1.5000"), None)
    assert state[(date(2026, 11, 1), "9002")] == (Decimal("2.0000"), clock.now)
    assert state[(date(2026, 11, 2), "9001")] == (Decimal("3.0000"), None)
    assert work_items(session, run)["SYN01:report"].response_count == 2


def test_empty_report_changes_nothing_and_out_of_range_rows_are_refused(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-1", "req-2", "req-3"]}
    fake.status = {"req-1": ["READY"], "req-2": ["READY"], "req-3": ["READY"]}
    fake.zips["req-1"] = report_zip(["2026-11-01,9001,a,S,90000001,1,0,,1.00,0,"])
    no_content = "No Content found. Either you do not have report data,,,,,,,,,,"
    fake.zips["req-2"] = report_zip([no_content])
    fake.zips["req-3"] = report_zip(["2026-12-05,9001,a,S,90000001,1,0,,1.00,0,"])
    clock = Clock(NOW)
    execute(session, fake, clock, stores={STORE_A: "SYN01"})
    clock.now += timedelta(hours=2)
    execute(session, fake, clock, stores={STORE_A: "SYN01"})
    # 空报表：范围内的旧行也不动（"No Content" 不当作"这段时间没花费"去清数据）
    assert [r.missing_since for r in perf_rows(session)] == [None]
    clock.now += timedelta(hours=2)
    run, _ = execute(session, fake, clock, stores={STORE_A: "SYN01"})
    assert work_items(session, run)["SYN01:report"].error_code == "WALMART_SEM_REPORT_OUT_OF_RANGE"
    assert requests(session)["req-3"].status == "failed"
    assert [r.missing_since for r in perf_rows(session)] == [None]


def test_failures_fail_the_run_but_keep_other_stores(session: Session) -> None:
    fake = FakeWalmart()
    fake.billing["SYN01"] = 429
    fake.billing["SYN02"] = [billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-1.00")]
    fake.request_ids = {"SYN01": ["req-a"], "SYN02": ["req-b"]}
    fake.status = {"req-a": ["ERROR"], "req-b": ["READY"]}
    fake.zips["req-b"] = report_zip(["2026-11-01,9001,a,S,90000001,1,0,,1.00,0,"])
    run, result = execute(session, fake, Clock(NOW))
    items = work_items(session, run)
    assert (items["SYN01:billing"].error_code, items["SYN01:billing"].http_status) == (
        "WALMART_SEM_RATE_LIMITED",
        429,
    )
    assert items["SYN01:report"].error_code == "WALMART_SEM_REPORT_ERROR"
    assert items["SYN02:billing"].status == items["SYN02:report"].status == "succeeded"
    assert (run.status, run.error_code) == ("failed", "WALMART_SEM_STORES_FAILED")
    assert "SYN01:billing:WALMART_SEM_RATE_LIMITED" in (run.error_message or "")
    assert result.failed == [
        "SYN01:billing:WALMART_SEM_RATE_LIMITED",
        "SYN01:report:WALMART_SEM_REPORT_ERROR",
    ]
    assert len(billing_rows(session, STORE_B)) == 1 and len(perf_rows(session, STORE_B)) == 1


def test_expired_request_is_replaced(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-old", "req-new"]}
    fake.status = {"req-old": ["INPROGRESS"], "req-new": ["READY"]}
    fake.zips["req-new"] = report_zip([])
    clock = Clock(NOW)
    execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(minutes=1))
    clock.now += handler_module.REPORT_EXPIRE
    execute(session, fake, clock, stores={STORE_A: "SYN01"})
    state = requests(session)
    assert (state["req-old"].status, state["req-old"].error) == (
        "expired",
        "WALMART_SEM_REPORT_NOT_READY",
    )
    assert state["req-new"].status == "downloaded"


def test_backfill_does_not_take_over_a_pending_or_recent_request(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a", "req-b"]}
    fake.status = {"req-a": ["INPROGRESS"], "req-b": ["READY"]}
    fake.zips["req-b"] = report_zip([])
    clock = Clock(NOW)
    execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(minutes=1))
    window = (datetime(2026, 4, 1, tzinfo=UTC), datetime(2026, 10, 31, tzinfo=UTC))
    run, _ = execute(
        session, fake, clock, stores={STORE_A: "SYN01"}, trigger="backfill", window=window
    )
    item = work_items(session, run)["SYN01:report"]
    assert item.error_code == handler_module.ERR_BACKFILL_BUSY
    assert len(fake.report_bodies("SYN01")) == 1
    assert requests(session)["req-a"].status == "submitted"
    # 重试（沿用窗口）在原请求过期后提交补数据的范围
    clock.now += handler_module.REPORT_EXPIRE
    retry, _ = execute(
        session, fake, clock, stores={STORE_A: "SYN01"}, trigger="retry", window=window
    )
    assert fake.report_bodies("SYN01")[-1] == p.report_body(date(2026, 4, 1), date(2026, 10, 31))
    assert retry.status == "succeeded"


# --------------------------------------------------------------------------- 租约（#381 审核 P2-1）


def _production_fakes(monkeypatch: pytest.MonkeyPatch, fake: FakeWalmart) -> None:
    monkeypatch.setattr(sync, "production_call", lambda: fake)
    monkeypatch.setattr(sync, "production_store_codes", lambda environ=None: {STORE_A: "SYN01"})
    # 测试里业务事务不提交，独立 session 续租看不到锁；这里只验证执行层的拿锁 / 回收
    monkeypatch.setattr(
        SyncRunExecutionService, "_heartbeat_sem_lock", staticmethod(lambda run_id: None)
    )


def test_execution_takes_the_lease_runs_and_releases_it(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a"]}
    _production_fakes(monkeypatch, fake)
    run, _ = make_run(session, "manual", status="queued")
    observed: list[timedelta] = []

    def observe_lease(run_id: Any) -> None:
        lock = IntegrationSyncRepository(session).get_lock_for_run(run_id)
        assert lock is not None
        observed.append(lock.expires_at - lock.heartbeat_at)

    monkeypatch.setattr(SyncRunExecutionService, "_heartbeat_sem_lock", staticmethod(observe_lease))
    SyncRunExecutionService(session).execute(run.id)
    assert observed and all(duration == SEM_LOCK_LEASE_DURATION for duration in observed)
    session.refresh(run)
    assert run.status == "succeeded"
    assert set(work_items(session, run)) == {"SYN01:billing", "SYN01:report"}
    locks = session.scalars(
        select(IntegrationSyncLock).where(IntegrationSyncLock.run_id == run.id)
    ).all()
    assert locks == []


def test_run_left_running_by_a_killed_worker_does_not_block_the_next_run(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a"]}
    _production_fakes(monkeypatch, fake)
    stale, _ = make_run(session, "schedule")
    # 35 分钟前拿到锁、最后一次续租后 5 分钟过期（约束要求 expires_at > acquired_at）
    acquired = datetime.now(UTC) - timedelta(minutes=35)
    session.add(
        IntegrationSyncLock(
            id=uuid4(),
            provider=WALMART_SEM_PROVIDER,
            interface_key=WALMART_SEM_SYNC_SPEC.interface_key,
            run_id=stale.id,
            lock_token_hash="0" * 64,
            acquired_at=acquired,
            heartbeat_at=acquired,
            expires_at=acquired + timedelta(minutes=5),
        )
    )
    session.flush()
    run, _ = make_run(session, "manual", status="queued")
    SyncRunExecutionService(session).execute(run.id)
    session.refresh(stale)
    session.refresh(run)
    assert (stale.status, stale.error_code) == ("failed", "SYNC_LOCK_LEASE_EXPIRED")
    assert run.status == "succeeded"


def test_lost_lease_stops_without_writing_more(session: Session) -> None:
    fake = FakeWalmart()
    calls = {"n": 0}

    def heartbeat() -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")

    run, interface = make_run(session)
    handler = WalmartSemSyncHandler(
        session, walmart=fake, store_codes=CODES, heartbeat=heartbeat, report_wait=timedelta(0)
    )
    with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
        handler.execute(run, interface)
    # 第一家店扣费做完；第二家店开始前续租失败，之后什么都没写
    assert set(work_items(session, run)) == {"SYN01:billing"}
    assert run.status == "running"


def test_protected_sem_submission_lease_loss_stops_handler(session: Session) -> None:
    gateway = Mock()
    adapter = _protected_adapter(gateway)
    operations: list[str] = []
    lost = False

    def dispatch(store_code: str, operation: str, **kwargs: Any) -> Result:
        nonlocal lost
        operations.append(operation)
        if operation == "sem_billing_history":
            return Result(
                200,
                {
                    "pagination": {
                        "pageNo": 0,
                        "pageSize": 200,
                        "totalCount": 0,
                        "totalPages": 1,
                    }
                },
            )
        assert operation == "report_request_create"
        lost = True
        return Result(200, {"requestId": "req-lost", "requestStatus": "RECEIVED"})

    def heartbeat() -> None:
        if lost:
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")

    gateway.call.side_effect = dispatch
    run, interface = make_run(session)
    handler = WalmartSemSyncHandler(
        session,
        walmart=adapter,
        store_codes={STORE_A: "SYN01"},
        heartbeat=heartbeat,
        clock=Clock(NOW),
        report_wait=timedelta(0),
    )
    with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
        handler.execute(run, interface)
    assert operations == ["sem_billing_history", "report_request_create"]
    assert "req-lost" not in requests(session)
    assert run.status == "running"
    assert work_items(session, run)["SYN01:report"].status == "running"


def test_sem_commit_guard_rolls_back_unpublished_billing(session: Session) -> None:
    fake = FakeWalmart()
    fake.billing["SYN01"] = [billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-1.00")]

    def guard() -> None:
        if fake.calls:
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")

    run, interface = make_run(session)
    handler = WalmartSemSyncHandler(
        session,
        walmart=fake,
        store_codes={STORE_A: "SYN01"},
        commit_guard=guard,
        clock=Clock(NOW),
        report_wait=timedelta(0),
    )
    with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
        handler.execute(run, interface)
    assert fake.paths("SYN01") == [p.BILLING_PATH]
    assert billing_rows(session) == []
    assert work_items(session, run)["SYN01:billing"].status == "running"


@pytest.mark.parametrize("expired", [False, True])
def test_sem_lease_renewal_never_revives_expired_lock(session: Session, expired: bool) -> None:
    run, _ = make_run(session)
    now = datetime.now(UTC)
    acquired = now - timedelta(minutes=20)
    expires = now + timedelta(minutes=-1 if expired else 1)
    lock = IntegrationSyncLock(
        id=uuid4(),
        provider=WALMART_SEM_PROVIDER,
        interface_key=WALMART_SEM_SYNC_SPEC.interface_key,
        run_id=run.id,
        lock_token_hash="0" * 64,
        acquired_at=acquired,
        heartbeat_at=acquired,
        expires_at=expires,
    )
    session.add(lock)
    session.flush()
    if expired:
        with pytest.raises(ProductInfoOneTimeRunError, match="SYNC_LOCK_LEASE_LOST"):
            SyncRunExecutionService._renew_sem_lease(session, run.id)
        assert lock.expires_at == expires
    else:
        SyncRunExecutionService._renew_sem_lease(session, run.id)
        assert lock.expires_at - lock.heartbeat_at == SEM_LOCK_LEASE_DURATION
        assert SEM_LOCK_LEASE_DURATION == timedelta(minutes=10)
        assert lock.heartbeat_at >= now


def test_unexpected_error_fails_the_run(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(WalmartSemSyncHandler, "_billing", boom)
    run, result = execute(session, FakeWalmart(), Clock(NOW))
    assert (result.status, run.status, run.error_code) == (
        "failed",
        "failed",
        "WALMART_SEM_UNEXPECTED_ERROR",
    )


def test_wait_settings_default_to_not_waiting(session: Session) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a"]}
    fake.status = {"req-a": ["INPROGRESS"]}
    clock = Clock(NOW)
    run, interface = make_run(session)
    handler = WalmartSemSyncHandler(
        session, walmart=fake, store_codes={STORE_A: "SYN01"}, clock=clock, sleep=clock.sleep
    )
    handler.execute(run, interface)
    assert clock.sleeps == 0
    item = work_items(session, run)["SYN01:report"]
    assert item.provider_message == handler_module.NOTE_PENDING
    # 接着等的运行：明细写实际要下载的范围
    clock.now += timedelta(hours=2)
    run2, interface2 = make_run(session)
    WalmartSemSyncHandler(
        session, walmart=fake, store_codes={STORE_A: "SYN01"}, clock=clock, sleep=clock.sleep
    ).execute(run2, interface2)
    params = work_items(session, run2)["SYN01:report_carry"].request_safe_params
    assert params["continued"] is True and params["from"] == ROLLING_START.isoformat()
    assert "SYN01:report" not in work_items(session, run2)


def test_empty_billing_answer_is_not_complete() -> None:
    fake = FakeWalmart()
    fake.billing["SYN01"] = []
    fetched = sync.fetch_billing(fake, "SYN01")
    assert fetched.rows == [] and fetched.total_count == 0 and fetched.complete is False


ONE_PAGE = {"pageNo": 0, "pageSize": 200, "totalCount": 1, "totalPages": 1}


class ShortBilling(FakeWalmart):
    """接口报的总数比实际给的行多（模拟没拉完整）。"""

    def __call__(self, *args: Any, **kwargs: Any) -> Result:
        result = super().__call__(*args, **kwargs)
        if args[2] == p.BILLING_PATH and isinstance(result.data, dict):
            result.data["pagination"]["totalCount"] += 50
        return result


def test_incomplete_billing_keeps_rows_but_fails_the_step_and_the_run(session: Session) -> None:
    """拉到 2 条、接口说有 52 条：拉到的照存、不标缺失，这一步和运行都记失败（#381 终审问题一）。"""
    old = billing_item("2026-11-01T08:00:00.000", "2026-10-30", "-7.00")
    sync.write_billing(
        session,
        store_id=STORE_A,
        store_code="SYN01",
        rows=p.parse_billing_page({"data": [old], "pagination": ONE_PAGE}).rows,
        complete=True,
        now=NOW,
    )
    fake = ShortBilling()
    fake.billing["SYN01"] = [
        billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-10.00"),
        billing_item("2026-11-29T08:30:00.000", "2026-11-27", "-9.00"),
    ]
    run, result = execute(session, fake, Clock(NOW), stores={STORE_A: "SYN01"})
    item = work_items(session, run)["SYN01:billing"]
    assert (item.status, item.error_code, item.response_count) == (
        "failed",
        "WALMART_SEM_BILLING_INCOMPLETE",
        2,
    )
    assert (run.status, run.error_code) == ("failed", "WALMART_SEM_STORES_FAILED")
    assert result.failed[0] == "SYN01:billing:WALMART_SEM_BILLING_INCOMPLETE"
    rows = billing_rows(session)
    assert len(rows) == 3 and all(r.missing_since is None for r in rows)


def test_empty_billing_with_existing_rows_fails_without_writing(session: Session) -> None:
    """接口突然返回 0 条而库里已有记录：不写、不标缺失，记失败；从没有记录的店返回 0 条算正常。"""
    fake = FakeWalmart()
    fake.billing["SYN01"] = [billing_item("2026-11-30T08:28:07.890", "2026-11-28", "-10.00")]
    execute(session, fake, Clock(NOW), stores={STORE_A: "SYN01"})
    fake.billing["SYN01"] = []
    run, _ = execute(session, fake, Clock(NOW), stores=CODES)
    items = work_items(session, run)
    assert items["SYN01:billing"].error_code == "WALMART_SEM_BILLING_EMPTY_UNEXPECTED"
    assert items["SYN02:billing"].status == "succeeded"
    assert [r.missing_since for r in billing_rows(session)] == [None]


def test_default_no_wait_with_three_runs_a_day_downloads_every_run(session: Session) -> None:
    """每天 3 次、默认不在任务里等：每次运行下载上一次的报表、再提交一份新的（自审 2026-12-01）。"""
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-1", "req-2", "req-3"]}
    fake.status = {"req-1": ["INPROGRESS", "READY"], "req-2": ["INPROGRESS", "READY"]}
    fake.zips["req-1"] = report_zip(["2026-11-20,9001,a,S,90000001,1,0,,1.00,0,"])
    fake.zips["req-2"] = report_zip(["2026-11-21,9001,a,S,90000001,1,0,,2.00,0,"])
    clock = Clock(NOW)
    for _ in range(3):
        execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(0))
        clock.now += timedelta(hours=8)
    state = requests(session)
    assert (state["req-1"].status, state["req-2"].status, state["req-3"].status) == (
        "downloaded",
        "downloaded",
        "submitted",
    )
    assert [r.report_date for r in perf_rows(session) if r.missing_since is None] == [
        date(2026, 11, 21)
    ]


def test_failed_status_check_keeps_the_old_request_and_submits_nothing(session: Session) -> None:
    """查状态本身失败：不提交新请求，旧请求留给下次再查（复审 P3-1）。"""
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-1", "req-2"]}
    # 查状态连续 3 次 520（重试 2 次后仍失败）
    fake.status = {"req-1": ["INPROGRESS", "HTTP520", "HTTP520", "HTTP520", "READY"]}
    fake.zips["req-1"] = report_zip(["2026-11-20,9001,a,S,90000001,1,0,,1.00,0,"])
    clock = Clock(NOW)
    execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(0))
    clock.now += timedelta(hours=8)
    run, _ = execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(0))
    items = work_items(session, run)
    assert items["SYN01:report_carry"].error_code == "WALMART_SEM_HTTP_520"
    assert "SYN01:report" not in items
    assert len(fake.report_bodies("SYN01")) == 1
    assert requests(session)["req-1"].status == "submitted"
    clock.now += timedelta(hours=8)
    execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(0))
    state = requests(session)
    assert (state["req-1"].status, state["req-2"].status) == ("downloaded", "submitted")


def test_backfill_downloads_a_ready_carried_request_then_submits_its_range(
    session: Session,
) -> None:
    """补数据碰上上一次已生成好的请求：先下载它，再提交补数据的范围（复审 P3-2）。"""
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-1", "req-2"]}
    fake.status = {"req-1": ["INPROGRESS", "READY"], "req-2": ["READY"]}
    fake.zips["req-1"] = report_zip([])
    fake.zips["req-2"] = report_zip(["2026-05-01,9001,a,S,90000001,1,0,,1.00,0,"])
    clock = Clock(NOW)
    execute(session, fake, clock, stores={STORE_A: "SYN01"}, wait=timedelta(0))
    clock.now += timedelta(hours=2)
    window = (datetime(2026, 4, 1, tzinfo=UTC), datetime(2026, 10, 31, tzinfo=UTC))
    run, _ = execute(
        session,
        fake,
        clock,
        stores={STORE_A: "SYN01"},
        trigger="backfill",
        window=window,
        wait=timedelta(0),
    )
    assert fake.report_bodies("SYN01")[-1] == p.report_body(date(2026, 4, 1), date(2026, 10, 31))
    state = requests(session)
    assert (state["req-1"].status, state["req-2"].status) == ("downloaded", "downloaded")
    assert run.status == "succeeded"
    assert [r.report_date for r in perf_rows(session)] == [date(2026, 5, 1)]


def test_report_download_refreshes_primary_mart_for_sem_task_scope(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeWalmart()
    fake.request_ids = {"SYN01": ["req-a"]}
    fake.status = {"req-a": ["READY"]}
    fake.zips["req-a"] = report_zip(["2026-12-09,9001,a,S,90000001,1,0,,2.00,0,"])
    day = date(2026, 12, 9)
    boundary = datetime(2026, 12, 9, tzinfo=UTC)
    clock = Clock(datetime(2026, 12, 12, 2, tzinfo=UTC))
    published: list[tuple[str, date]] = []

    def publish(db: Session, account: str, report_day: date, heartbeat: Callable[[], None]) -> int:
        assert db is session
        published.append((account, report_day))
        heartbeat()
        return 1

    monkeypatch.setattr(handler_module, "refresh_official_sem_day", publish)
    run, _ = execute(
        session,
        fake,
        clock,
        trigger="backfill",
        stores={STORE_A: "SYN01"},
        window=(boundary, boundary),
    )
    assert run.source_account_ref == WALMART_SEM_SOURCE_REF == "walmart-sem"
    assert [(row.source_account_ref, row.report_date) for row in perf_rows(session)] == [
        ("primary", day)
    ]
    assert requests(session)["req-a"].status == "downloaded"
    assert published == [("primary", day)]
    assert work_items(session, run)[f"{day.isoformat()}:mart"].status == "succeeded"
    assert run.status == "succeeded"


def test_protected_sem_pending_report_blocks_a_different_submission_key() -> None:
    gateway = Mock()
    adapter = _protected_adapter(gateway)
    adapter.bind_heartbeat(lambda: None)
    ledger = Mock()
    ledger.has_open_for_actor.return_value = True
    adapter._ledger = ledger
    with pytest.raises(sync.SemSyncError, match="WALMART_WRITE_PENDING_REVIEW"):
        adapter(
            "SYN01",
            "POST",
            p.REPORT_REQUEST_PATH,
            query=p.REPORT_QUERY,
            body=p.report_body(date(2026, 11, 1), date(2026, 11, 30)),
            submission_key="sem:report:another-attempt",
        )
    ledger.has_open_for_actor.assert_called_once_with(
        store_code="SYN01", operation_key="report_request_create", actor_uid="walmart-sem-sync"
    )
    gateway.call.assert_not_called()


def test_shared_report_busy_defers_without_resubmission(session: Session) -> None:
    from app.integrations.walmart.gateway import GatewayError

    gateway = Mock()
    adapter = _protected_adapter(gateway)
    gateway.call.side_effect = [
        Result(
            200, {"pagination": {"pageNo": 0, "pageSize": 200, "totalCount": 0, "totalPages": 1}}
        ),
        GatewayError("WALMART_WRITE_PENDING_REVIEW"),
    ]
    run, interface = make_run(session)
    handler = WalmartSemSyncHandler(
        session,
        walmart=adapter,
        store_codes={STORE_A: "SYN01"},
        heartbeat=lambda: None,
        clock=Clock(NOW),
        report_wait=timedelta(0),
    )
    handler.execute(run, interface)
    item = work_items(session, run)["SYN01:report"]
    assert item.provider_message == "WALMART_WRITE_PENDING_REVIEW"
    assert item.response_count == 0
    assert not requests(session)
    assert gateway.call.call_count == 2
