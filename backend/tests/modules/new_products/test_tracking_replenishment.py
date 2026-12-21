"""No database or Lingxing requests: service/schema contract regression tests."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import get_type_hints
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.api import ApiError
from app.modules.new_products import replenishment as r
from app.modules.new_products.schemas import TrackingReplenishmentWrite

KEY = ("account-a", "store-a", "item-a")


def body(**changes):
    values = dict(
        source_account_ref=KEY[0],
        store_id=KEY[1],
        item_id=KEY[2],
        request_id=uuid4(),
        requested_qty=50,
        reason="按库存需求补货",
    )
    values.update(changes)
    return TrackingReplenishmentWrite(**values)


@pytest.mark.parametrize(
    "values",
    [
        dict(requested_qty=0),
        dict(reason="  "),
        dict(tracking_reason="1234567890"),
        dict(tracking_version=0),
        dict(tracking_reason="123456789", tracking_version=0),
    ],
)
def test_bad_input(values):
    with pytest.raises(ValidationError):
        body(**values)


def test_optional_tracking_fields():
    assert body().tracking_reason is None
    assert body(tracking_reason=" 1234567890 ", tracking_version=0).tracking_reason == "1234567890"


class Session:
    def __init__(self, registry):
        self.results = iter([None, registry, None])
        self.added = []
        self.commits = 0
        self.rollbacks = 0
        self.flushes = 0

    def execute(self, *args, **kwargs):
        return None

    def scalar(self, *args, **kwargs):
        return next(self.results)

    def add(self, value):
        self.added.append(value)

    def flush(self):
        self.flushes += 1

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def setup(monkeypatch, *, final="打品成功", pending=False, prior=None):
    registry = SimpleNamespace(
        id=uuid4(),
        source_account_ref=KEY[0],
        store_id=KEY[1],
        item_id=KEY[2],
        sku="SKU",
        product_name="product",
        msku="MSKU",
        store_name="store",
        owner_name="owner",
    )
    db = Session(registry)
    called = []
    listing = SimpleNamespace(
        local_sku="SKU", gtin="GTIN", model_dump=lambda **k: {"local_sku": "SKU", "gtin": "GTIN"}
    )

    class Service:
        def __init__(self, *a, **k):
            self.write_repo = SimpleNamespace(active_purchase=lambda *a, **k: pending)

        def _listing(self, *a, **k):
            return listing

        def save_tracking(self, accounts, value, actor, *, commit):
            assert commit is False
            called.append(("tracking", value.decision))

        def _final_decisions(self, *a):
            return (
                {KEY: SimpleNamespace(result=final, snapshot={}, decided_at=None)} if final else {}
            )

        def _event(self, *a):
            called.append(a)

    from app.modules.new_products import tracking_archive

    monkeypatch.setattr(tracking_archive, "states", lambda *a: {})
    monkeypatch.setattr(r, "NewProductService", Service)
    monkeypatch.setattr(r, "historical_snapshots", lambda *a: {})
    monkeypatch.setattr(r, "find", lambda *a, **k: prior)
    return db, registry, called


@pytest.mark.parametrize("combined", [False, True])
def test_submit_independent_or_combined(monkeypatch, combined):
    db, reg, called = setup(monkeypatch)
    request = body(**({"tracking_reason": "1234567890", "tracking_version": 0} if combined else {}))
    data = r.submit(db, None, {KEY[0]}, request, "actor")
    assert data["application_id"] == str(request.request_id)
    assert data["status"] == "submitted" and db.commits == 1
    assert len(db.added) == 1 and db.added[0].registry_id == reg.id
    assert db.added[0].facts_snapshot_json["tracking_result"] == "打品成功"
    assert (("tracking", "打品成功") in called) == combined


@pytest.mark.parametrize(
    "state,pending,code",
    [
        ("打品失败", False, "NP_REPLENISHMENT_SUCCESS_REQUIRED"),
        (None, False, "NP_REPLENISHMENT_SUCCESS_REQUIRED"),
        ("打品成功", True, "NP_REPLENISHMENT_PENDING"),
    ],
)
def test_reject_ineligible_or_duplicate(monkeypatch, state, pending, code):
    db, _, _ = setup(monkeypatch, final=state, pending=pending)
    with pytest.raises(ApiError) as exc:
        r.submit(db, None, {KEY[0]}, body(), "actor")
    assert exc.value.code == code and db.commits == 0 and db.rollbacks == 1 and not db.added


def test_replay_is_same_application(monkeypatch):
    db, reg, _ = setup(monkeypatch)
    req = body()
    old = SimpleNamespace(
        id=req.request_id,
        status="submitted",
        applicant_id="actor",
        requested_qty=req.requested_qty,
        application_reason=req.reason,
        facts_snapshot_json={},
    )
    monkeypatch.setattr(r, "find", lambda *a, **k: (old, reg))
    assert r.submit(db, None, {KEY[0]}, req, "actor")["application_id"] == str(old.id)
    assert not db.added and db.commits == 1
    with pytest.raises(ApiError) as exc:
        r.submit(db, None, {KEY[0]}, req.model_copy(update={"requested_qty": 99}), "actor")
    assert exc.value.code == "NP_REPLENISHMENT_IDEMPOTENCY_CONFLICT"


def test_approval_record_uses_distinct_kind(monkeypatch):
    db, reg, _ = setup(monkeypatch)
    row = SimpleNamespace(
        id=uuid4(),
        status="submitted",
        applicant_id="actor",
        requested_qty=50,
        approved_qty=None,
        application_reason="reason",
        created_at=datetime.now(UTC),
        reviewed_at=None,
        reviewed_by=None,
        facts_snapshot_json={"listing": {}, "tracking_result": "打品成功"},
    )
    item = r.approval_item(row, reg, "leader", True)
    assert item.purchase_details["purchase_kind"] == "replenishment"
    assert item.can_review and item.purchase_details["requested_qty"] == 50
    assert not r.approval_item(row, reg, "actor", True).can_review
    assert r.approval_item(row, reg, "actor", True, True).can_review


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_decision_does_not_modify_tracking_or_initial_purchase(monkeypatch, decision):
    from app.modules.new_products import purchase_plan_service as transport

    db, reg, called = setup(monkeypatch)
    row = SimpleNamespace(
        id=uuid4(),
        status="submitted",
        applicant_id="actor",
        requested_qty=50,
        approved_qty=None,
        facts_snapshot_json={"purchase_kind": "replenishment", "tracking_result": "打品成功"},
    )
    monkeypatch.setattr(r, "find", lambda *a, **k: (row, reg))
    monkeypatch.setattr(transport, "ensure_no_attempt", lambda *a: None)

    def fake_plan(session, app, actor, store, qty, *, replenishment_reload):
        assert app.id == row.id and app.version == 1 and replenishment_reload().id == row.id
        called.append(("plan", store, qty))
        return {"plan_sn": "test-only"}

    monkeypatch.setattr(transport, "create_and_record_local_plan", fake_plan)
    payload = SimpleNamespace(
        expected_version=1,
        decision=decision,
        note="审核说明测试",
        purchase_store_id="store-a",
        approved_qty=45,
    )
    r.decide(db, {KEY[0]}, row.id, payload, "leader")
    assert row.status == decision and db.commits == 1
    assert row.approved_qty == (45 if decision == "approved" else None)
    assert (("plan", "store-a", 45) in called) == (decision == "approved")
    assert r.version(row) == 2
    assert not db.added


@pytest.mark.parametrize("combined", [False, True])
def test_submission_uses_tracking_page_permission(monkeypatch, combined):
    from importlib import import_module

    routes = import_module("app.modules.new_products.router")
    dependency = get_type_hints(routes.submit_tracking_replenishment, include_extras=True)
    assert dependency["principal"] == routes.TrackingRead
    payload = body(**({"tracking_reason": "1234567890", "tracking_version": 0} if combined else {}))
    principal = SimpleNamespace(user_id="operator", permissions=frozenset({routes.TRACKING_VIEW}))
    accounts = frozenset({KEY[0]})
    db, source, request = object(), object(), object()
    calls = []

    def submit(db_arg, source_arg, accounts_arg, payload_arg, actor):
        calls.append((db_arg, source_arg, accounts_arg, payload_arg, actor))
        return {"status": "submitted"}

    monkeypatch.setattr(r, "submit", submit)
    monkeypatch.setattr(routes, "success_response", lambda request, **kwargs: kwargs["data"])
    result = routes.submit_tracking_replenishment(request, payload, db, principal, accounts, source)
    assert result == {"status": "submitted"}
    assert calls == [(db, source, accounts, payload, "operator")]
