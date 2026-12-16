"""评价加速器快照日售价：每份快照用自己快照日当天（UTC）结束前最近一次监控价（不连库）。"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from app.modules.review_accelerator.service import pick_prices


def at(day: str, hour: int = 12) -> datetime:
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=UTC)


def test_each_snapshot_uses_its_own_date_price() -> None:
    """A 10-05 快照、B 10-20 快照、A 10-12 调价：A 用调价前的价，B 用 10-20 当天的价；
    A 同月两份快照（调价前后）各用各的。"""
    history = {
        ("S", "A"): [(at("2031-10-01"), Decimal("10")), (at("2031-10-12"), Decimal("8"))],
        ("S", "B"): [(at("2031-10-20", 23), Decimal("5"))],
    }
    keys = [
        ("S", "A", date(2031, 10, 5)),
        ("S", "B", date(2031, 10, 20)),
        ("S", "A", date(2031, 10, 19)),
    ]
    prices = pick_prices(history, keys)
    assert prices[("S", "A", date(2031, 10, 5))] == Decimal("10")
    assert prices[("S", "B", date(2031, 10, 20))] == Decimal("5")
    assert prices[("S", "A", date(2031, 10, 19))] == Decimal("8")


def test_no_price_before_snapshot_is_empty() -> None:
    history = {("S", "A"): [(at("2031-10-12"), Decimal("8"))]}
    assert pick_prices(history, [("S", "A", date(2031, 10, 5))]) == {
        ("S", "A", date(2031, 10, 5)): None
    }
    assert pick_prices({}, [("S", "Z", date(2031, 10, 5))]) == {("S", "Z", date(2031, 10, 5)): None}
