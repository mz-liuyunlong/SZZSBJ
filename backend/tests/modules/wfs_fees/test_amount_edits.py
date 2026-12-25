from decimal import Decimal

import pytest
from sqlalchemy import select

import tests.modules.wfs_fees.synth as S
from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.wfs_fees import amount_edits as edits
from app.modules.wfs_fees import reader
from app.modules.wfs_fees.models import WalmartWfsFeeLine
from tests.modules.wfs_fees.test_postgresql import (
    RK_1103,
    _lines,
    _upload,
)
from tests.modules.wfs_fees.test_postgresql import (
    service as service,
)
from tests.modules.wfs_fees.test_postgresql import (
    session as session,
)

ACTOR = Principal(user_id="test", permissions=frozenset({"*"}))


def prepare(db, row, amount):
    target = edits.Target(amount=amount, currency_code="USD", expected_version=row.edit_version)
    preview = edits.preview_for(db, ACTOR, row.id, target)
    body = edits.Confirm(
        **target.model_dump(),
        confirmed=True,
        preview_token=preview.preview_token,
        reason="差额核实",
        evidence="SYN-111",
    )
    return preview, body


def upload(service, value="-5.27"):
    _upload(
        service,
        S.settlement([S.fee("LostInventory", "2026-10-21", value, gtin=S.GTIN_1, ref="R1")]),
        store_id=S.STORE_A,
    )


def test_preview_edit_replay_stale_reimport_revoke(service, session):
    upload(service)
    [row] = _lines(session, fee_type="LostInventory")
    preview, body = prepare(session, row, "6.27")
    assert preview.delta_before == 1 and preview.delta_after == 0
    assert row.override_usd is None
    first = edits.save(session, ACTOR, row.id, body, "first", "req")
    assert edits.save(session, ACTOR, row.id, body, "first", "req") == first
    assert row.amount_usd == Decimal("5.27") and row.effective_usd == Decimal("6.27")
    with pytest.raises(ApiError) as err:
        edits.save(session, ACTOR, row.id, body, "stale", "req")
    assert err.value.code == "STALE_VERSION"
    upload(service)
    assert row.edit_version == 1 and not row.edit_conflict
    f = reader.LineFilter(store_id=S.STORE_A, report_key=RK_1103)
    assert reader.summary(session, f)[1] == Decimal("6.27")
    assert reader.list_lines(session, f, page=1, page_size=50)[1] == 1
    upload(service, "-4.10")
    assert row.edit_conflict
    _, undo = prepare(session, row, None)
    edits.save(session, ACTOR, row.id, undo, "undo", "req-undo")
    assert row.override_usd is None
    assert not row.edit_conflict and row.edit_version == 2
    assert [e.action for e in edits.history(session, ACTOR, row.id)] == ["revoke", "edit"]


def test_edit_preserves_allocations_and_requires_fresh_preview(service, session):
    upload(service)
    [row] = _lines(session, fee_type="LostInventory")
    service.adjust(
        row.id,
        kind="realloc",
        payload={
            "shares": [{"gtin": S.GTIN_1, "amount": "3.27"}, {"gtin": S.GTIN_2, "amount": "2.00"}]
        },
        reason="合成",
        actor="test",
        request_id="req",
    )
    preview, body = prepare(session, row, "6.2701")
    assert len(preview.portions) == 2
    assert sum(c.after for c in preview.portions) == Decimal("6.2701")
    row.allocation_basis = "another user changed the allocation"
    row.updated_at = edits.utc_now()
    session.flush()
    with pytest.raises(ApiError) as err:
        edits.save(session, ACTOR, row.id, body, "first", "req")
    assert err.value.code == "STALE_VERSION"
    _, body = prepare(session, row, "6.2701")
    edits.save(session, ACTOR, row.id, body, "first", "req")
    children = list(
        session.scalars(select(WalmartWfsFeeLine).where(WalmartWfsFeeLine.parent_line_id == row.id))
    )
    assert sum(c.effective_usd for c in children) == row.effective_usd
    assert sum(c.amount_usd for c in children) == row.amount_usd
