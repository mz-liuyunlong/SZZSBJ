from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.api import ApiError
from app.modules.new_products import tracking_archive as archive
from app.modules.new_products import tracking_read as reader

KEY = ("primary", "store1", "item1")
KEY2 = ("primary", "store2", "item2")


def test_archive_state_reads_exact_listing_identity():
    class DB:
        def execute(self, statement, params):
            assert params["event"] == archive.EVENT
            assert "store1" in params["wanted"] and "store2" in params["wanted"]
            assert "ORDER BY" in str(statement)
            return SimpleNamespace(
                mappings=lambda: [
                    {
                        "a": KEY[0],
                        "s": KEY[1],
                        "i": KEY[2],
                        "payload_json": {"archived": True, "version": 1},
                        "actor_id": "u",
                        "created_at": datetime.now(UTC),
                    }
                ]
            )

    result = archive.states(DB(), [KEY, KEY2])
    assert result[KEY]["archived"] is True and KEY2 not in result


def test_archive_filter_is_before_board_and_detail_counts(monkeypatch):
    rows = [
        dict(
            identity=KEY,
            sku="DUP",
            grade="A",
            owner="one",
            category="Kitchen",
            first_wfs="2026-10-01",
        ),
        dict(
            identity=KEY2,
            sku="DUP",
            grade="A",
            owner="two",
            category="Kitchen",
            first_wfs="2026-10-01",
        ),
    ]
    monkeypatch.setattr(reader, "historical_snapshots", lambda *a: {KEY: {}, KEY2: {}})
    monkeypatch.setattr(reader, "scoped_projection", lambda *a, **kw: rows)
    monkeypatch.setattr(reader, "local_preview_item_ids", lambda: None)
    monkeypatch.setattr(
        reader,
        "_saved_decisions",
        lambda *a: {KEY: {"manual_decision": "打品失败"}, KEY2: {"manual_decision": "打品成功"}},
    )
    monkeypatch.setattr(
        reader, "archive_states", lambda *a: {KEY: {"archived": True, "version": 1}}
    )
    active = reader._projection(None, None, frozenset({"primary"}))
    archived = reader._projection(None, None, frozenset({"primary"}), archive_status="archived")
    assert [r["identity"] for r in active] == [KEY2]
    assert [r["identity"] for r in archived] == [KEY]
    assert reader._group(active, "owner")[0]["failed"] == 0
    from datetime import date

    board = reader.board_summary(
        None, None, frozenset({"primary"}), date(2026, 10, 1), date(2026, 12, 7)
    )
    assert (
        board["counts"]["pool"] == 1
        and board["counts"]["success"] == 1
        and board["counts"]["failed"] == 0
    )


def test_archive_version_conflict_never_appends(monkeypatch):
    class DB:
        rolled_back = False

        def rollback(self):
            self.rolled_back = True

    db = DB()
    monkeypatch.setattr(archive, "lock", lambda *a: None)
    monkeypatch.setattr(reader, "_projection", lambda *a, **kw: [{"identity": KEY}])
    monkeypatch.setattr(archive, "states", lambda *a: {KEY: {"archived": True, "version": 2}})
    payload = SimpleNamespace(
        source_account_ref=KEY[0],
        store_id=KEY[1],
        item_id=KEY[2],
        archived=False,
        expected_version=1,
        reason="",
    )
    with pytest.raises(ApiError) as error:
        archive.save(db, None, {KEY[0]}, payload, "u", "r")
    assert error.value.code == "NP_TRACKING_ARCHIVE_CONFLICT" and db.rolled_back
