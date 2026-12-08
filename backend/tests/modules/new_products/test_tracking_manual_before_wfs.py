"""Manual outcome gate regression; no real DB, external APIs or scoring calls."""

from types import SimpleNamespace

import pytest

from app.core.api import ApiError
from app.modules.new_products import tracking_archive, tracking_read
from app.modules.new_products.service import NewProductService

KEY = ("primary", "store-a", "item-a")
ACCOUNTS = frozenset({KEY[0]})


def setup(monkeypatch, *, enrolled=True, archived=False):
    class DB:
        def __init__(self):
            self.added = []
            self.committed = False
            self.rolled_back = False

        def execute(self, *args, **kwargs):
            return None

        def scalar(self, *args, **kwargs):
            return None

        def add(self, row):
            self.added.append(row)

        def commit(self):
            self.committed = True

        def rollback(self):
            self.rolled_back = True

    db = DB()
    events = []
    monkeypatch.setattr(tracking_archive, "lock", lambda *args: None)
    monkeypatch.setattr(tracking_archive, "states", lambda *args: {KEY: {"archived": archived}})
    monkeypatch.setattr(
        tracking_read,
        "_saved_decisions",
        lambda *args: {
            KEY: {"purchase_status": "approved" if enrolled else None, "approved_qty": 0}
        },
    )
    fake = SimpleNamespace(
        db=db,
        _listing=lambda *args, **kwargs: object(),
        repo=SimpleNamespace(first_wfs_date=lambda *args: None),
        write_repo=SimpleNamespace(tracking=lambda *args: None, rule_version=lambda *args: None),
        _final_decisions=lambda *args: {},
        score=lambda *args: {
            "facts": {"first_wfs_available_date_la": None, "elapsed_days": None},
            "evaluation": {"total": None},
        },
        _event=lambda *args: events.append(args),
    )
    return fake, db, events


def payload(decision="打品失败", reason="尚未发货人工复盘判断结果", version=0):
    return SimpleNamespace(
        source_account_ref=KEY[0],
        store_id=KEY[1],
        item_id=KEY[2],
        decision=decision,
        reason=reason,
        expected_version=version,
    )


@pytest.mark.parametrize("decision", ["打品成功", "打品失败"])
def test_manual_result_without_first_wfs(monkeypatch, decision):
    fake, db, events = setup(monkeypatch)
    got = NewProductService.save_tracking(
        fake, ACCOUNTS, payload(decision), "operator", allow_revision=True
    )
    assert got["decision"] == decision and got["version"] == 1
    assert db.committed and len(db.added) == len(events) == 1
    assert db.added[0].evaluated_facts["first_wfs_available_date_la"] is None
    assert db.added[0].evaluated_facts["elapsed_days"] is None


@pytest.mark.parametrize(
    "kwargs, flags, code",
    [
        ({}, {}, "NEW_PRODUCT_TRACKING_NOT_STARTED"),
        ({"allow_revision": True}, {"enrolled": False}, "NP_TRACKING_NOT_FOUND"),
        ({"allow_revision": True}, {"archived": True}, "NP_TRACKING_ARCHIVED"),
    ],
)
def test_existing_guards_remain(monkeypatch, kwargs, flags, code):
    fake, db, events = setup(monkeypatch, **flags)
    with pytest.raises(ApiError) as error:
        NewProductService.save_tracking(fake, ACCOUNTS, payload(), "operator", **kwargs)
    assert error.value.code == code and not db.committed and not db.added and not events


def test_stale_version_and_short_reason_are_rejected(monkeypatch):
    fake, db, events = setup(monkeypatch)
    for body, code in [
        (payload(version=1), "NEW_PRODUCT_TRACKING_CONFLICT"),
        (payload(reason="太短"), "NEW_PRODUCT_TRACKING_REASON_REQUIRED"),
    ]:
        with pytest.raises(ApiError) as error:
            NewProductService.save_tracking(fake, ACCOUNTS, body, "operator", allow_revision=True)
        assert error.value.code == code
    assert not db.committed and not db.added and not events
