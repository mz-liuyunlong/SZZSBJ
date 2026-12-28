from datetime import date
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest
from starlette.requests import Request

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.walmart_bills import bills_router as api
from app.modules.walmart_bills import official_files as f

from . import test_recon_payout as fixtures

session = fixtures.session
DAY = date(2026, 12, 15)
DATA = (
    b"Transaction Type,Currency,Total Payable,Period End Date,Amount,"
    b"Customer Order #,Purchase Order #,Partner GTIN\r\n"
    b"Number of Lines in file 3   \r\n"
    b"PaymentSummary,USD,31.75,12/12/2026\r\n"
    b"Sale,USD,,,14.94,123,,\r\n"
    b"Release Reserve,USD,,,16.81,,,\r\n"
)


def test_official_contract():
    from app.integrations.walmart.unified_api import reviewed_registry

    req = reviewed_registry().prepare(
        "recon_legacy_file", params={"reportDate": "12152026", "reportVersion": "v1"}
    )
    assert req.response_kind == "file"


def test_catalog_and_batch(tmp_path, session, monkeypatch):
    monkeypatch.setattr(f, "directory", lambda: tmp_path)
    monkeypatch.setattr(
        api.RbacRepository, "append_audit_event", lambda self, **kw: events.append(kw)
    )
    events = []
    user = Principal(user_id="1", is_super_admin=True)
    req = Request({"type": "http"})
    p = fixtures.add_period(session, "101", "a", DAY, "14.94")
    assert api.board(session, user).items[0].difference is None
    out = BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr("report.csv", DATA)
    f.archive(tmp_path, "101", "SYN01", DAY, DATA)
    f.archive(tmp_path, "102", "SYN02", DAY, out.getvalue())
    values = api.board(session, user).items
    assert len(values) == 2 and next(v for v in values if v.store == "101").difference == Decimal(
        "16.81"
    )
    assert p.walmart_total_payable is None
    batch = api.Batch(items=[api.Key(store=s, day=DAY) for s in ("101", "102")])
    with pytest.raises(ApiError):
        api.download(
            req,
            session,
            Principal(user_id="1", permissions=frozenset({api.VIEW, api.DOWNLOAD})),
            batch,
        )
    monkeypatch.setattr(
        api.RbacRepository,
        "resolve_user_data_scope",
        lambda self, user_id, scope_type: {"101"} if scope_type == "finance_store" else {"primary"},
    )
    limited = Principal(user_id="2", permissions=frozenset({api.VIEW, api.DOWNLOAD, api.SENSITIVE}))
    assert [x.store for x in api.board(session, limited).items] == ["101"]
    with pytest.raises(ApiError):
        api.download(req, session, limited, batch)
    assert not events
    response = api.download(req, session, user, batch)
    with ZipFile(BytesIO(response.body)) as zipped:
        assert zipped.read("SYN01/2026-12-15.csv") == DATA
        assert zipped.read("SYN02/2026-12-15.zip") == out.getvalue()
    assert len(events) == 1
    (tmp_path / "101" / DAY.isoformat() / "official.csv").write_bytes(b"changed")
    with pytest.raises(ApiError):
        api.download(req, session, user, batch)


def test_invalid(tmp_path):
    for raw in (b"", b"not a report", DATA + DATA):
        with pytest.raises(ValueError):
            f.archive(tmp_path, "101", "SYN01", DAY, raw)


def test_schedule_projection(monkeypatch):
    from datetime import UTC, datetime

    from celery.schedules import crontab

    from app.celery_app import celery_app
    from app.modules.walmart_bills.bill_schedule import plan, walmart_plan

    now = datetime(2026, 12, 28, 10, tzinfo=UTC)
    key = "walmart-bills-recon-payout-weekly"
    monkeypatch.setitem(
        celery_app.conf.beat_schedule,
        key,
        {"schedule": crontab(minute=30, hour=20, day_of_week="2")},
    )
    wm = walmart_plan(now)
    assert wm.frequency == "每周三 04:30"
    assert wm.next_at.isoformat() == "2026-12-30T04:30:00+08:00"
    monkeypatch.delitem(celery_app.conf.beat_schedule, key)
    assert walmart_plan(now).state == "disabled"
    assert plan("0 20 * * *", True, now).frequency == "每天 04:00"
    assert plan("0 20 * * *", False, now).next_at is None
    assert plan("*/15 * * * *", True, now).frequency == "每 15 分钟"
    assert plan("invalid", True, now).state == "invalid"
    assert plan("5 22 * * 6", True, now, now.replace(day=27)).state == "overdue"


def test_live_schedule_refresh():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.modules.walmart_bills.bill_schedule import read_schedules

    cfg = SimpleNamespace(
        is_enabled=True, schedule_enabled=True, schedule_cron="0 20 * * *", next_run_at=None
    )
    db = Mock()
    db.execute.return_value.one_or_none.return_value = (cfg, True)
    assert read_schedules(db).lingxing.frequency == "每天 04:00"
    cfg.schedule_cron = "15 22 * * 0"
    assert read_schedules(db).lingxing.frequency == "每周一 06:15"
    cfg.schedule_enabled = False
    assert read_schedules(db).lingxing.state == "disabled"


def test_legacy_principal_scope(monkeypatch):
    from types import SimpleNamespace

    assert api.allowed(None, SimpleNamespace(is_super_admin=True, user_id="10")) is None
    assert api.allowed(None, SimpleNamespace(is_super_admin=True, user_id="preview")) == set()
    monkeypatch.setattr(
        api.RbacRepository,
        "resolve_user_data_scope",
        lambda self, user_id, scope_type: (
            {"primary"} if scope_type == "source_account" else {"101"}
        ),
    )
    assert api.allowed(None, SimpleNamespace(is_super_admin=False, user_id="10")) == {"101"}


def test_archive_validates_totals_and_early_period(tmp_path):
    from app.modules.walmart_bills.report_details import parse_csv

    info = parse_csv(DAY, DATA)
    assert info.accounts == {"Release Reserve": Decimal("16.81")}
    assert info.transactions == 2
    for bad in (
        DATA.replace(b"file 3", b"file 2"),
        DATA.replace(b"14.94", b"14.93"),
        DATA.split(b"Sale")[0],
    ):
        with pytest.raises(ValueError):
            parse_csv(DAY, bad)
    delayed = DATA.replace(b"12/12/2026", b"10/10/2026")
    with pytest.raises(ValueError):
        parse_csv(DAY, delayed, "x_MP_11152026_reconciliationreport_v1.csv")
    assert parse_csv(DAY, delayed, "x_MP_12152026_reconciliationreport_v1.csv").total == Decimal(
        "31.75"
    )


def test_offline_evidence_is_never_an_original(tmp_path, session, monkeypatch):
    import gzip
    import json

    monkeypatch.setattr(f, "directory", lambda: tmp_path)
    blob = gzip.compress(
        json.dumps(
            {
                "day": str(DAY),
                "code": "SYN01",
                "start": "2026-12-01",
                "end": "2026-12-12",
                "currency": "USD",
                "total": "31.75",
                "lines": [
                    ["Sale", "", "14.94", "", False],
                    ["Release Reserve", "", "16.81", "", True],
                ],
            }
        ).encode()
    )
    f.archive_details(tmp_path, "101", "SYN01", DAY, blob)
    assert not f.catalog(tmp_path, None)
    assert not f.report_catalog(tmp_path, {"102"})
    user = Principal(user_id="1", is_super_admin=True)
    item = api.board(session, user).items[0]
    assert not item.available and item.official_count == 2 and item.lingxing is None
    period = fixtures.add_period(session, "101", "earlier", DAY, "14.94")
    item = api.board(session, user).items[0]
    assert (
        item.complete
        and item.difference == Decimal("16.81")
        and period.walmart_total_payable is None
    )
    assert not item.available
    with pytest.raises(ValueError):
        f.archive_details(tmp_path, "101", "SYN02", DAY, blob)


def test_sync_store_idempotent(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    monkeypatch.setattr(f, "_actor", lambda code: object())
    monkeypatch.setattr(f.time, "sleep", lambda _: None)
    dates = SimpleNamespace(ok=True, data={"availableApReportDates": ["12152026"]})
    gateway = Mock()
    gateway.call.side_effect = [dates, SimpleNamespace(ok=True, file_bytes=DATA), dates]
    for _ in range(2):
        f.sync_store(tmp_path, "101", "CN2501", gateway, None, True)
    assert gateway.call.call_count == 3
    assert gateway.call.call_args_list[1].kwargs["params"] == {
        "reportVersion": "v1",
        "reportDate": "12152026",
    }


def test_json_report_keeps_verified_net_gap(tmp_path):
    import gzip
    import json

    raw = {
        "day": str(DAY),
        "code": "SYN01",
        "start": "2026-11-01",
        "end": "2026-11-14",
        "currency": "USD",
        "total": "9.83",
        "net": "20.56",
        "lines": [["Sale", "", "20.56", "", False]],
    }
    item = f.archive_details(tmp_path, "101", "SYN01", DAY, gzip.compress(json.dumps(raw).encode()))
    assert item.details.net_gap == Decimal("-10.73")
    assert item.details.total == Decimal("9.83")
    raw["net"] = "21"
    with pytest.raises(ValueError, match="NET_MISMATCH"):
        f.archive_details(tmp_path, "101", "SYN01", DAY, gzip.compress(json.dumps(raw).encode()))


def test_archive_limits_stores(monkeypatch):
    from app.modules.finance_walmart import routing
    from app.modules.walmart_bills import recon_payout_sync as sync

    codes = {"1": "CN2501", "2": "CN2502", "3": "CN2601"}
    monkeypatch.setattr(sync, "production_store_codes", lambda: codes)
    monkeypatch.setattr(routing, "gateway_stores", lambda _: frozenset({"*"}))
    assert f.archive_stores() == {"1": "CN2501", "3": "CN2601"}
    monkeypatch.setattr(routing, "gateway_stores", lambda _: frozenset({"CN2601"}))
    assert f.archive_stores() == {"3": "CN2601"}
