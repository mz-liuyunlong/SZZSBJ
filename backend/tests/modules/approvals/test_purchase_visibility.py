"""Execute both purchase adapters against isolated, synthetic workbench records."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import JSON, Column, MetaData, Table, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.modules.approvals import new_product_purchase_bridge as bridge
from app.modules.approvals.schemas import ApprovalQuery
from app.modules.new_products import replenishment
from app.modules.new_products.models import (
    ActionEvent,
    NewProductRegistry,
    NewProductReplenishmentApplication,
    PurchaseApplication,
)


@pytest.fixture(params=[PurchaseApplication, NewProductReplenishmentApplication])
def purchases(request, monkeypatch):
    model = request.param
    engine = create_engine("sqlite://")
    meta = MetaData()
    # Keep the mapped models unchanged. Only the in-memory test tables use JSON.
    for source in (NewProductRegistry, ActionEvent, model):
        Table(
            source.__tablename__,
            meta,
            *(
                Column(
                    c.name, JSON if isinstance(c.type, JSONB) else c.type, primary_key=c.primary_key
                )
                for c in source.__table__.columns
            ),
        )
    meta.create_all(engine)
    ids = {}
    monkeypatch.setattr(bridge, "load_usd_cny_rates", lambda session: {})
    monkeypatch.setattr(bridge, "purchase_reference_evidence", lambda *args: {})
    with Session(engine) as session:
        for label, applicant, status, handler in [
            ("self", "me", "submitted", None),
            ("queue", "alice", "submitted", None),
            ("own-done", "me", "approved", "alice"),
            ("done", "alice", "approved", "me"),
            ("no", "alice", "rejected", "me"),
            ("unrelated", "alice", "rejected", "bob"),
            ("outside", "alice", "submitted", None),
        ]:
            account = "other" if label == "outside" else "primary"
            registry_id = uuid4()
            ids[label] = uuid4()
            key = dict(source_account_ref=account, store_id="store", item_id=label)
            session.add(NewProductRegistry(id=registry_id, **key))
            fields = (
                dict(**key, score_snapshot={}, request_reason=label, suggested_qty=1)
                if model is PurchaseApplication
                else dict(registry_id=registry_id, facts_snapshot_json={}, application_reason=label)
            )
            session.add(
                model(
                    id=ids[label],
                    applicant_id=applicant,
                    status=status,
                    reviewed_by=handler,
                    requested_qty=2,
                    created_at=datetime.now(UTC),
                    **fields,
                )
            )
        session.flush()
        adapter = bridge.NewProductPurchaseBridge(session)

        def page(tab, reviewer=False, view_all=False, **kwargs):
            args = (ApprovalQuery(tab=tab, **kwargs), {"primary"}, "me", reviewer)
            if model is PurchaseApplication:
                return adapter.list(*args, view_all=view_all)
            return replenishment.list_page(session, *args, view_all=view_all)

        def detail(label, reviewer=False, view_all=False):
            if model is PurchaseApplication:
                return adapter.detail(ids[label], {"primary"}, "me", reviewer, view_all=view_all)
            return replenishment.detail(
                session, {"primary"}, ids[label], "me", reviewer, view_all=view_all
            )

        yield page, detail
    engine.dispose()


@pytest.mark.parametrize("view", ["mine", "created", "all"])
def test_purchase_tabs_use_identity_before_count_and_paging(purchases, view):
    page, _ = purchases
    assert page("pending", view=view)[1].total == 0
    data, meta = page("pending", reviewer=True, view=view)
    assert meta.total == 1 and data.items[0].reason == "queue" and data.items[0].can_review
    assert page("approved", view=view)[0].items[0].reason == "done"
    assert page("rejected", reviewer=True, view=view)[1].total == 1
    assert page("rejected", reviewer=True, keyword="unrelated", view=view)[1].total == 0
    data, meta = page("my_submissions", view_all=True, view=view)
    assert {item.reason for item in data.items} == {"self", "own-done"}
    data, meta = page("pending", view_all=True, page_size=1, page=2, view=view)
    assert meta.total == 2 and len(data.items) == 1 and not data.items[0].can_review


def test_purchase_details_follow_visible_relationships(purchases):
    _, detail = purchases
    assert detail("own-done").reason == "own-done"
    assert detail("no").reason == "no"
    assert detail("queue", reviewer=True).can_review
    assert not detail("queue", view_all=True).can_review
    assert not detail("self", reviewer=True, view_all=True).can_review
    assert detail("unrelated", view_all=True).reason == "unrelated"
    for label, kwargs in [
        ("unrelated", {"reviewer": True}),
        ("queue", {}),
        ("outside", {"view_all": True}),
    ]:
        try:
            # Replenishment returns None for the route's initial-purchase fallback.
            assert detail(label, **kwargs) is None
        except ApiError as exc:
            assert exc.status_code == 404
