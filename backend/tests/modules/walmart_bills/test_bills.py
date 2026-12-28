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
    b"Transaction Type,Currency,Total Payable,Period End Date\r\n"
    b"PaymentSummary,USD,31.75,12/12/2026\r\n"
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
        "resolve_business_scope",
        lambda self, u, scope_type: {"101"} if scope_type == "finance_store" else {"primary"},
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
