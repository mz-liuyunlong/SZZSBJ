"""WFS 费用报表自动拉取（WF-1）的纯逻辑：不连数据库、不调接口（全部合成数据）。

带数据库的一条龙（投递、防重复、复用、限频、超时、导入）在 test_report_sync_postgresql.py。
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

import tests.modules.wfs_fees.synth as S
from app.modules.wfs_fees.parsing import parse, storage_days_check
from app.modules.wfs_fees.report_models import JOB_TYPES, REPORT_TYPES, REVIEW_ACCELERATOR
from app.modules.wfs_fees.report_sync import pii, switches
from app.modules.wfs_fees.report_sync import walmart as wm
from app.modules.wfs_fees.report_sync.planner import (
    SETTLEMENT,
    STORAGE,
    ExistingJob,
    PlannedJob,
    plan,
    settlement_window,
)
from app.modules.wfs_fees.report_sync.review_accelerator import collect, snapshot_rows
from app.modules.wfs_fees.report_sync.steps import (
    STEP_DOWNLOAD,
    STEP_POLL,
    STEP_REVIEW,
    STEP_SUBMIT,
    known_warning,
    reusable_request,
    step_of,
    time_limits,
    warning_entries,
)

NOW = datetime(2026, 12, 12, 2, 0, tzinfo=UTC)
A, B = S.STORE_A, S.STORE_B

# 实拍表头（2026-11-12 结算报表原件第一行；票 sp-reuse-adcompare_v1 的仓储费表头）——不能被拦
REAL_SETTLEMENT_HEADER = (
    "Order ID,Order Line Number,PO Number,PO Line Number,Transaction Type,Reason Code,Detail,"
    "WFS Reference ID,Transaction Date and Time,Quantity,Billing Method,Partner ID,GTIN,"
    "Item Name,Category,Subcategory,Net Payable,Customer Order ID,Order Channel ID,"
    "Original Amount,Discount Savings"
).split(",")
REAL_STORAGE_HEADER = [
    "GTIN",
    "SKU",
    "Item ID",
    "Item Name",
    "Length (in)",
    "Width (in)",
    "Height (in)",
    "Weight (lb)",
    "Standard: daily storage fee per unit",
    "Peak: daily storage fee per unit",
    "Long-term (366-450 days): daily storage fee per unit",
    "Long-term (450+ days): daily storage fee per unit",
    "Standard: average daily units available",
    "Peak: average daily units available",
    "Long-term (366-450 days): average daily units available",
    "Long-term (450+ days): average daily units available",
    "Days in report period",
    "Final storage fee",
    "Original Amount",
    "Discount Savings",
]


def _csv(rows: list[list[str]]) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode()


def _job(store: str, kind: str, start: date, end: date, status: str, created: date, code=None):
    return ExistingJob(store, kind, start, end, status, created, code)


# ---------------------------------------------------------------- 排期


def test_settlement_window_does_not_create_storage_without_bills():
    today = date(2026, 12, 12)
    assert settlement_window(today) == (date(2026, 10, 28), date(2026, 12, 11))
    assert settlement_window(today, 14) == (date(2026, 11, 28), date(2026, 12, 11))
    assert plan(today, [A], []) == [PlannedJob(A, SETTLEMENT, *settlement_window(today))]


def test_plan_first_day_two_types_per_store_review_only_when_switched_on():
    today = date(2026, 12, 12)
    planned = plan(
        today,
        [B, A],
        [],
        storage_windows=[
            PlannedJob(s, STORAGE, date(2026, 11, 14), date(2026, 11, 27)) for s in [A, B]
        ],
    )
    assert planned == [
        PlannedJob(A, SETTLEMENT, date(2026, 10, 28), date(2026, 12, 11)),
        PlannedJob(A, STORAGE, date(2026, 11, 14), date(2026, 11, 27)),
        PlannedJob(B, SETTLEMENT, date(2026, 10, 28), date(2026, 12, 11)),
        PlannedJob(B, STORAGE, date(2026, 11, 14), date(2026, 11, 27)),
    ]
    with_review = plan(today, [A], [], review_accelerator_enabled=True)
    assert PlannedJob(A, REVIEW_ACCELERATOR, today, today) in with_review


def test_plan_is_idempotent_within_a_day_and_skips_active_jobs():
    today = date(2026, 12, 12)
    window = settlement_window(today)
    month = (date(2026, 11, 14), date(2026, 11, 27))
    existing = [
        _job(A, SETTLEMENT, *window, "imported", today),
        _job(A, STORAGE, *month, "submitted", today),
    ]
    assert plan(today, [A], existing, storage_windows=[PlannedJob(A, STORAGE, *month)]) == []
    # 第二天：结算报表换了窗口要再排；仓储费还在等就不排
    tomorrow = today + timedelta(days=1)
    assert plan(tomorrow, [A], existing) == [
        PlannedJob(A, SETTLEMENT, *settlement_window(tomorrow))
    ]


def test_plan_storage_stops_after_import_retries_failed_next_day_but_not_pii_or_days():
    today = date(2026, 12, 12)
    month = (date(2026, 11, 14), date(2026, 11, 27))
    window = settlement_window(today)
    base = [_job(A, SETTLEMENT, *window, "imported", today)]
    done = base + [_job(A, STORAGE, *month, "empty", date(2026, 12, 3))]
    assert plan(today, [A], done, storage_windows=[PlannedJob(A, STORAGE, *month)]) == []
    failed_yesterday = base + [_job(A, STORAGE, *month, "failed", date(2026, 12, 11))]
    assert plan(today, [A], failed_yesterday, storage_windows=[PlannedJob(A, STORAGE, *month)]) == [
        PlannedJob(A, STORAGE, *month)
    ]
    failed_today = base + [_job(A, STORAGE, *month, "failed", today)]
    assert plan(today, [A], failed_today, storage_windows=[PlannedJob(A, STORAGE, *month)]) == []
    pii_blocked = base + [_job(A, STORAGE, *month, "pii_blocked", date(2026, 12, 4))]
    assert plan(today, [A], pii_blocked, storage_windows=[PlannedJob(A, STORAGE, *month)]) == []
    days = base + [
        _job(A, STORAGE, *month, "failed", date(2026, 12, 4), "WFS_STORAGE_DAYS_MISMATCH")
    ]
    assert plan(today, [A], days, storage_windows=[PlannedJob(A, STORAGE, *month)]) == []


def test_plan_review_accelerator_weekly():
    today = date(2026, 12, 12)
    window = settlement_window(today)
    month = (date(2026, 11, 14), date(2026, 11, 27))
    base = [
        _job(A, SETTLEMENT, *window, "imported", today),
        _job(A, STORAGE, *month, "imported", today),
    ]
    six_days = base + [_job(A, REVIEW_ACCELERATOR, today, today, "imported", date(2026, 12, 6))]
    assert plan(today, [A], six_days, review_accelerator_enabled=True) == []
    week = base + [_job(A, REVIEW_ACCELERATOR, today, today, "imported", date(2026, 12, 5))]
    assert plan(today, [A], week, review_accelerator_enabled=True) == [
        PlannedJob(A, REVIEW_ACCELERATOR, today, today)
    ]


def test_job_types_whitelist_matches_migration():
    assert REPORT_TYPES == ("SETTLEMENT", "WFS_STORAGE_FEE")
    assert JOB_TYPES == ("SETTLEMENT", "WFS_STORAGE_FEE", "REVIEW_ACCELERATOR")


# ---------------------------------------------------------------- 个人信息


def test_pii_real_headers_are_not_blocked():
    settlement = _csv([REAL_SETTLEMENT_HEADER, ["1" * 13, "1", "2" * 13, "1", "Fee"] + [""] * 16])
    storage = _csv([REAL_STORAGE_HEADER, [S.GTIN_1, "SKU-1", "30000000001"] + ["1"] * 17])
    assert pii.scan(settlement) == []
    assert pii.scan(storage) == []
    # 合成报表（测试库用的）也不拦
    assert pii.scan(S.settlement([S.fee("WFSStorageFee", "2026-10-07", "-1")])) == []
    assert pii.scan(S.storage([(S.GTIN_1, "SKU-1", "1.00", "1.00", "0")])) == []


@pytest.mark.parametrize(
    "header",
    ["Customer Name", "Buyer Email", "Ship To Address", "Recipient Phone", "Zip Code", "Email"],
)
def test_pii_header_hits_return_column_names_only(header):
    content = _csv([["Order ID", header], ["1", "x"]])
    assert pii.scan(content) == [header]


def test_pii_values_email_and_separated_phone_but_not_plain_numbers_or_dates():
    content = _csv(
        [
            ["Order ID", "Detail", "Quantity"],
            ["1", "someone@example.com", "1"],
            ["2", "(555) 123-4567", "3.5"],
            ["3", "5551234567", "2026-10-07"],
        ]
    )
    assert pii.scan(content) == ["Detail"]


# ---------------------------------------------------------------- 通道


@dataclass
class _Result:
    status_code: int
    data: Any = None
    zip_bytes: bytes | None = None


class _Coded(RuntimeError):
    """和 GatewayError 一样：args[0] / .code 是稳定码。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _raises(code: str):
    def call(*_a, **_k):
        raise _Coded(code)

    return call


def test_only_the_five_report_operations_are_allowed():
    assert wm.REPORT_OPERATIONS == {
        "report_requests_list",
        "report_request_create",
        "report_request_status_get",
        "report_download",
        "review_accelerator_items",
    }
    with pytest.raises(wm.RemoteFailure, match="OPERATION_NOT_ALLOWED"):
        wm.call(lambda *a, **k: _Result(200), "HK2612", "wfs_inbound_shipment_create")


def test_call_maps_route_and_walmart_errors_to_report_codes():
    calls = []

    def ok(store, key, *, params=None, body=None):
        calls.append((store, key, params, body))
        return _Result(200, {"x": 1})

    assert wm.call(ok, "HK2612", "report_requests_list", params={"reportType": "SETTLEMENT"}).data
    assert calls == [("HK2612", "report_requests_list", {"reportType": "SETTLEMENT"}, None)]
    with pytest.raises(wm.RateLimited):
        wm.call(lambda *a, **k: _Result(429), "HK2612", "report_requests_list")
    with pytest.raises(wm.RemoteFailure, match="WFS_REPORT_HTTP_500"):
        wm.call(lambda *a, **k: _Result(500), "HK2612", "report_requests_list")
    # 线路没就绪：一定没发出 → NotReady（不计失败）
    for code in (
        "WFS_STORE_SERVER_NOT_ROUTED",
        "WFS_STORE_SERVER_SSH_FAILED",
        "WFS_STORE_EXECUTOR_MISMATCH",
        "WFS_STORE_TOKEN_UNAVAILABLE",
    ):
        with pytest.raises(wm.NotReady) as caught:
            wm.call(_raises(code), "HK2612", "report_download")
        assert str(caught.value).startswith("WFS_REPORT_ROUTE_")
    # 交出去了没有可信答复 → OutcomeUnknown
    for code in ("WFS_STORE_SERVER_NO_REPLY", "WFS_STORE_SERVER_RESULT_UNKNOWN"):
        with pytest.raises(wm.OutcomeUnknown):
            wm.call(_raises(code), "HK2612", "report_request_create")
    with pytest.raises(wm.TooLarge, match="WFS_REPORT_TOO_LARGE"):
        wm.call(_raises("WFS_EXEC_DOWNLOAD_TOO_LARGE"), "HK2612", "report_download")
    # 其他「一定没发出」的码（脚本联网前拒绝、操作不允许）→ NotSent，不是结果不明
    not_sent = (
        "WFS_EXEC_BODY_DENIED",
        "WFS_STORE_SERVER_OPERATION_DENIED",
        "WFS_EXEC_INPUT_TOO_LARGE",
    )
    for code in not_sent:
        with pytest.raises(wm.NotSent):
            wm.call(_raises(code), "HK2612", "report_request_create")
    with pytest.raises(wm.RemoteFailure) as caught:
        wm.call(_raises("WFS_EXEC_DOWNLOAD_HOST_DENIED"), "HK2612", "report_download")
    assert str(caught.value) == "WFS_REPORT_EXEC_DOWNLOAD_HOST_DENIED"
    assert not isinstance(caught.value, (wm.TooLarge, wm.OutcomeUnknown))
    # 不像稳定码的异常文字不外传
    with pytest.raises(wm.RemoteFailure) as caught:
        wm.call(_raises("secret body text"), "HK2612", "report_requests_list")
    assert str(caught.value) == "WFS_REPORT_REMOTE__Coded"

    class Soft(Exception):
        pass

    def slow(*_a, **_k):
        raise Soft

    # 软超时原样抛出，交给步骤记成 WFS_REPORT_STEP_TIMEOUT，不被归成网关错误
    with pytest.raises(Soft):
        wm.call(slow, "HK2612", "report_requests_list", passthrough=(Soft,))
    with pytest.raises(wm.RemoteFailure, match="WFS_REPORT_REMOTE_Soft"):
        wm.call(slow, "HK2612", "report_requests_list")


def test_finance_package_has_no_cloud_direct_route():
    """刘云龙终审 #427：wfs_fees 里没有任何云函数直连的入口。"""
    import ast
    from pathlib import Path

    import app.modules.wfs_fees as pkg

    root = Path(pkg.__file__).parent
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [alias.name for alias in node.names]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            for name in names:
                assert "generic_client" not in name and name != "call_walmart", path


def test_reusable_request_matches_range_prefers_ready_and_skips_old_or_failed():
    def req(rid, start, end, status, submitted):
        return {
            "requestId": rid,
            "requestStatus": status,
            "requestSubmissionDate": submitted,
            "payload": {"dataStartTime": f"{start}T00:00:00Z", "dataEndTime": f"{end}T23:59:59Z"},
        }

    start, end = date(2026, 11, 1), date(2026, 11, 30)
    requests = [
        req("other-range", "2026-11-01", "2026-11-15", "READY", "2026-12-10T00:00:00Z"),
        req("failed", "2026-11-01", "2026-11-30", "ERROR", "2026-12-11T00:00:00Z"),
        req("too-old", "2026-11-01", "2026-11-30", "READY", "2026-11-01T00:00:00Z"),
        req("received", "2026-11-01", "2026-11-30", "RECEIVED", "2026-12-11T00:00:00Z"),
        req("ready", "2026-11-01", "2026-11-30", "READY", "2026-12-07T00:00:00Z"),
    ]
    found = reusable_request(requests, start, end, NOW)
    assert found is not None and found[:2] == ("ready", "READY")
    assert reusable_request(requests[:3], start, end, NOW) is None
    assert reusable_request(requests[3:4], start, end, NOW)[:2] == ("received", "RECEIVED")


# ---------------------------------------------------------------- 步骤


@dataclass
class _JobStub:
    status: str
    report_type: str = SETTLEMENT
    walmart_status: str | None = None


def test_step_of_and_time_limits():
    assert step_of(_JobStub("queued")) == STEP_SUBMIT
    assert step_of(_JobStub("queued", REVIEW_ACCELERATOR)) == STEP_REVIEW
    assert step_of(_JobStub("submitted", walmart_status="RECEIVED")) == STEP_POLL
    assert step_of(_JobStub("submitted", walmart_status="READY")) == STEP_DOWNLOAD
    assert step_of(_JobStub("imported")) is None
    assert time_limits(STEP_SUBMIT) == (540, 570)
    assert time_limits(STEP_POLL) == (300, 330)
    assert time_limits(STEP_DOWNLOAD) == (420, 450)
    assert time_limits(STEP_REVIEW) == (600, 630)


def test_three_known_parser_warnings_are_not_alerts():
    content = S.settlement(
        [
            S.fee("FulfillmentFee", "2026-10-07", "-3.45", gtin=S.GTIN_1, ref="F1"),
            S.fee("StorageFee", "", "-1.00"),
            S.fee("InboundTransportationFee", "2026-10-08", "-2.00", po=S.CARGO),
        ]
    )
    texts = parse(content).warnings
    assert len(texts) == 3
    assert all(known_warning(text) for text in texts)
    assert warning_entries(["别的警告"]) == [{"text": "别的警告", "known": False}]


def test_storage_days_check_warns_only_when_days_differ_from_period():
    month = S.storage([(S.GTIN_1, "SKU-1", "1.00", "1.00", "0")])  # 合成行写 14 天
    ok = parse(
        month, fee_source="storage", period_start=date(2026, 10, 3), period_end=date(2026, 10, 16)
    )
    assert storage_days_check(ok) == []
    off = parse(
        month, fee_source="storage", period_start=date(2026, 11, 1), period_end=date(2026, 11, 30)
    )
    assert storage_days_check(off) == ["仓储费报表天数和账期不一致：账期 30 天；14 天 1 行"]


# ---------------------------------------------------------------- 评价加速器


def test_review_collect_pages_until_empty_per_status():
    pages = {
        ("ENROLLED", "*"): {"items": [{"itemId": "1"}, {"itemId": "2"}], "nextScrollId": "s2"},
        ("ENROLLED", "s2"): {"items": [{"itemId": "3"}], "nextScrollId": "s3"},
        ("ENROLLED", "s3"): {"items": []},
        ("COMPLETE", "*"): {"items": [{"itemId": "2", "itemStatus": "COMPLETE"}]},
    }
    calls: list[tuple[str, str]] = []

    def page(status: str, scroll: str):
        calls.append((status, scroll))
        return _Result(200, pages[(status, scroll)])

    items = collect(page, ("ENROLLED", "COMPLETE"), max_pages=10)
    assert calls == [("ENROLLED", "*"), ("ENROLLED", "s2"), ("ENROLLED", "s3"), ("COMPLETE", "*")]
    assert sorted(i["itemId"] for i in items) == ["1", "2", "3"]
    assert collect(page, ("ENROLLED",), max_pages=1) and len(calls) == 5


def test_review_snapshot_rows_carry_date_range_and_no_private_keys():
    @dataclass
    class Job:
        id: Any
        source_account_ref: str
        store_id: str
        period_start: date

    job = Job(uuid4(), "primary", A, date(2026, 12, 12))
    rows = snapshot_rows(
        job,
        [
            {
                "itemId": "9",
                "sku": "S9",
                "itemStatus": "ENROLLED",
                "reviewsCollected": "3",
                "_filter_status": "ENROLLED",
            }
        ],
        NOW,
        date_range="7DAYS",
    )
    assert rows[0]["date_range"] == "7DAYS"
    assert rows[0]["reviews_collected"] == 3
    assert rows[0]["snapshot_date"] == date(2026, 12, 12)
    assert "_filter_status" not in rows[0]["raw_row"]


def test_review_switches_default_off_and_status_whitelist():
    assert switches.review_accelerator_enabled({}) is False
    assert switches.review_accelerator_enabled({switches.ENV_REVIEW_ENABLED: "1"}) is True
    assert switches.review_statuses({}) == ("ENROLLED",)
    env = {switches.ENV_REVIEW_STATUSES: "enrolled, COMPLETE,enrolled"}
    assert switches.review_statuses(env) == ("ENROLLED", "COMPLETE")
    bad = {switches.ENV_REVIEW_STATUSES: 'ENROLLED,"}'}
    assert switches.review_statuses(bad) == ("ENROLLED",)


@pytest.mark.parametrize(
    ("raw", "days"), [(None, 45), ("21", 21), ("14", 14), ("13", 45), ("60", 45), ("x", 45)]
)
def test_settlement_lookback_days_configurable_within_14_to_45(raw, days):
    env = {} if raw is None else {switches.ENV_SETTLEMENT_LOOKBACK: raw}
    assert switches.settlement_lookback_days(env) == days
    planned = plan(date(2026, 12, 12), [A], [], settlement_lookback_days=days)
    assert planned[0].period_start == date(2026, 12, 12) - timedelta(days=days)


def test_dispatch_step_passes_time_limits(monkeypatch):
    from app.modules.wfs_fees import tasks
    from app.modules.wfs_fees.report_sync.steps import Dispatch

    sent: dict[str, Any] = {}
    monkeypatch.setattr(tasks.report_step_task, "apply_async", lambda **kw: sent.update(kw))
    soft, hard = time_limits(STEP_DOWNLOAD)
    item = Dispatch(uuid4(), STEP_DOWNLOAD, uuid4(), soft, hard)
    tasks.dispatch_step(item)
    assert sent["soft_time_limit"] == 420 and sent["time_limit"] == 450
    assert sent["args"] == [str(item.job_id), str(item.token)]
    assert sent["queue"] == "integration"


# ---------------------------------------------------------------- 任务中心处理器


class _StubSession:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        pass


@dataclass
class _Run:
    status: str = "running"
    trigger_type: str = "schedule"
    provider: str = "walmart"
    interface_key: str = "walmartWfsFeeReports"
    config_id: Any = None
    source_account_ref: str = "walmart-wfs-fee-reports"
    id: Any = None
    error_code: str | None = None
    error_message: str | None = None
    finished_at: datetime | None = None


@dataclass
class _Interface:
    handler_key: str = "walmart.wfs_fee_reports.v2"
    outbound_enabled: bool = True


@pytest.mark.parametrize(
    ("run", "interface"),
    [
        (_Run(trigger_type="import", config_id=uuid4()), _Interface()),
        (_Run(config_id=uuid4()), _Interface(outbound_enabled=False)),
        (_Run(config_id=uuid4()), _Interface(handler_key="walmart.sem_ads.v1")),
        (_Run(config_id=None), _Interface()),
    ],
)
def test_handler_refuses_without_authorization_and_never_dispatches(run, interface):
    from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
        WalmartWfsFeeReportsHandler,
    )

    sent: list[Any] = []
    session = _StubSession()
    handler = WalmartWfsFeeReportsHandler(
        session,  # type: ignore[arg-type]
        store_codes={A: "ZZ1"},
        dispatch=sent.append,
        clock=lambda: NOW,
    )
    assert handler.execute(run, interface) == "failed"  # type: ignore[arg-type]
    assert run.status == "failed" and run.error_code == "WFS_REPORT_NOT_AUTHORIZED"
    assert sent == [] and session.commits == 1


def test_registry_family_and_time_limit():
    from app.modules.integration_sync.execution_registry import (
        EXECUTION_FAMILIES,
        execution_time_limits,
    )

    assert EXECUTION_FAMILIES[("walmart", "walmartWfsFeeReports")] == "walmart_wfs_fee"
    assert execution_time_limits("walmart", "walmartWfsFeeReports")[1] == 600


# ---------------------------------------------------------------- 线路：能跑的店（刘云龙第 3 条）


def test_legacy_hosts_cannot_authorize_or_exclude_gateway_stores():
    from app.integrations.walmart.gateway import ENV_STORE_MAP
    from app.modules.wfs_fees.report_sync import store_route

    env = {
        "FINANCE_WFS_REPORT_STORES": "HK2612, hk2613,bad",
        "SZZSBJ_WALMART_WFS_STORE_HOSTS": '{"HK2612":"wmt-hk2612"}',
        ENV_STORE_MAP: '{"1001":"HK2612","1002":"HK2613"}',
    }
    assert store_route.eligible_stores(env) == {}
    env["SZZSBJ_WALMART_AUTO_APPROVAL_STORES"] = "HK2613"
    env["FINANCE_WFS_REPORT_STORES"] = "HK2612"
    assert store_route.eligible_stores(env) == {"1002": "HK2613"}
    assert store_route.gate(None, "HK2613", "1001", env) == store_route.PAUSED
    env["SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE"] = "legacy"
    assert store_route.eligible_stores(env) == {}


def test_handler_with_no_store_to_run_schedules_and_dispatches_nothing(monkeypatch):
    from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
        WalmartWfsFeeReportsHandler,
    )

    sent: list[Any] = []
    session = _StubSession()
    handler = WalmartWfsFeeReportsHandler(
        session,  # type: ignore[arg-type]
        store_codes={},
        dispatch=sent.append,
        clock=lambda: NOW,
    )
    monkeypatch.setattr(handler, "_preflight", lambda run, interface: object())
    run = _Run(config_id=uuid4())
    assert handler.execute(run, _Interface()) == "failed"  # type: ignore[arg-type]
    assert run.error_code == "WFS_REPORT_NO_STORES"
    assert sent == [] and session.commits == 1


@pytest.mark.parametrize(
    ("status", "key", "cursor", "override"),
    [
        (400, "review_accelerator_items", "*", {"description": "Seller not enrolled"}),
        (400, "review_accelerator_items", "*", {"description": "Item not enrolled in program"}),
        (
            400,
            "review_accelerator_items",
            "*",
            {"description": "Seller is not enrolled in Ads program"},
        ),
        (
            400,
            "review_accelerator_items",
            "*",
            {"description": "Seller may not be enrolled in program"},
        ),
        (400, "review_accelerator_items", "*", {"category": "Validation"}),
        (400, "review_accelerator_items", "*", {"severity": None}),
        (400, "review_accelerator_items", "next", {}),
        (400, "report_requests_list", "*", {}),
        (403, "review_accelerator_items", "*", {}),
        (500, "review_accelerator_items", "*", {}),
        (429, "review_accelerator_items", "*", {}),
    ],
)
def test_review_not_enrolled_requires_exact_context(status, key, cursor, override):
    entry = {
        "category": "Authorization",
        "severity": "ERROR",
        "description": "Seller is not enrolled in this program.",
        **override,
    }
    for detail in (None, {}, {"errors": [entry]}, {"errors": [entry, entry]}, {"errors": ["bad"]}):
        response = SimpleNamespace(status_code=status, provider_error=detail)
        kind = wm.RateLimited if status == 429 else wm.RemoteFailure
        with pytest.raises(kind) as exc:
            wm.call(
                lambda *a, value=response, **kw: value,
                "synthetic",
                key,
                params={"scrollId": cursor},
            )
        assert type(exc.value) is kind


def test_review_not_enrolled_is_per_store_and_requires_a_single_error():
    entry = {
        "category": "Authorization",
        "severity": "ERROR",
        "description": "Seller is not enrolled in the Review Accelerator program. Please enroll.",
    }
    result = SimpleNamespace(status_code=400, provider_error={"errors": [entry, entry]})

    def call():
        wm.call(
            lambda *a, **kw: result,
            "synthetic",
            "review_accelerator_items",
            params={"scrollId": "*"},
        )

    with pytest.raises(wm.RemoteFailure) as exc:
        call()
    assert type(exc.value) is wm.RemoteFailure
    result.provider_error = {"errors": [entry]}
    with pytest.raises(wm.SellerNotEnrolled, match="^WFS_REPORT_HTTP_400$"):
        call()
    today = NOW.date()
    old = ExistingJob(
        A,
        REVIEW_ACCELERATOR,
        today,
        today,
        "empty",
        today - timedelta(days=20),
        "WFS_REVIEW_SELLER_NOT_ENROLLED",
        NOW,
    )
    jobs = plan(today, [A, B], [old], now=NOW, review_accelerator_enabled=True)
    assert [j.store_id for j in jobs if j.report_type == REVIEW_ACCELERATOR] == [B]
