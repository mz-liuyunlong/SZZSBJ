"""Two manual outcomes; retired statuses remain pending without data rewriting."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.modules.new_products import tracking_read as reader
from app.modules.new_products.schemas import TrackingWrite


@pytest.mark.parametrize("decision", ["打品成功", "打品失败"])
def test_new_manual_choices(decision):
    value = TrackingWrite(
        source_account_ref="primary",
        store_id="s",
        item_id="i",
        decision=decision,
        reason="人工确认当前产品经营结果",
        expected_version=0,
    )
    assert value.decision == decision


@pytest.mark.parametrize("decision", ["继续观察", "需要优化", "不做", "未判定"])
def test_retired_choices_are_not_writable(decision):
    with pytest.raises(ValidationError):
        TrackingWrite(
            source_account_ref="primary",
            store_id="s",
            item_id="i",
            decision=decision,
            reason="人工确认当前产品经营结果",
            expected_version=0,
        )


def test_no_do_and_legacy_pending_classification():
    assert reader._outcome({"tracking": "不做"}) == "undecided"
    assert reader._outcome({"tracking": "继续观察"}) == "undecided"
    assert reader._outcome({"tracking": "需要优化"}) == "undecided"
    assert reader._outcome({"tracking": "等待开售"}) == "undecided"


def test_board_retired_no_do_is_pending_not_failure(monkeypatch):
    def row(i, decision):
        return {
            "id": i,
            "item": i,
            "sku": i,
            "name": i,
            "owner": "operator",
            "grade": "A",
            "has_initial_grade": True,
            "category": "test",
            "arrival": "2026-09-01",
            "entry": "2026-09-01",
            "tracking": decision,
        }

    rows = [row("s", "打品成功"), row("f", "打品失败"), row("n", "不做"), row("p", "未判定")]
    monkeypatch.setattr(reader, "_projection", lambda *a, **kw: rows)
    out = reader.board_summary(
        None, None, frozenset({"primary"}), date(2026, 9, 1), date(2026, 12, 1)
    )
    assert out["counts"]["pool"] == 4
    assert out["counts"]["failed"] == 1 and "not_do" not in out["counts"]
    assert out["counts"]["due"] == 2 and {r["id"] for r in out["due"]} == {"n", "p"}
    assert out["owners"][0]["rate"] == 50.0
    assert out["success_rate"] == 25.0  # unchanged denominator: all nonarchived pool
    assert all("not_do" not in r for r in out["observations"])
    assert sum(r["pending"] for r in out["observations"]) == 2
