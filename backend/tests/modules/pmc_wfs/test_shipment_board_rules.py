"""WFS 货件看板规则（PRP PR-4 §2.4～§2.7）：纯函数，不连数据库。"""

from datetime import date

import pytest

from app.modules.pmc_wfs import board_rules as r

SHIP = date(2026, 10, 1)


def test_actual_takes_the_earlier_of_this_container_zhongyi_and_own_walmart_sign() -> None:
    got = r.arrival(
        r.ArrivalInputs(SHIP, zhongyi_signed=date(2026, 11, 5), walmart_signed=date(2026, 11, 3))
    )
    assert (got.date, got.source) == (date(2026, 11, 3), "walmart_signed")
    got = r.arrival(
        r.ArrivalInputs(SHIP, zhongyi_signed=date(2026, 11, 2), walmart_signed=date(2026, 11, 3))
    )
    assert (got.date, got.source) == (date(2026, 11, 2), "zhongyi_signed")


@pytest.mark.parametrize(
    ("inputs", "expected", "source"),
    [
        (dict(zhongyi_eta=date(2026, 11, 9)), date(2026, 11, 9), "zhongyi_eta"),
        (
            dict(channel="美东直航", port_actual=date(2026, 11, 1)),
            date(2026, 11, 13),
            "port_actual",
        ),
        (
            dict(channel="COSCO 快船", sail_actual=date(2026, 10, 5)),
            date(2026, 10, 28),
            "sail_actual",
        ),
        (dict(channel="芝加哥专线", port_eta=date(2026, 11, 1)), date(2026, 11, 19), "port_eta"),
        (dict(lingxing_eta=date(2026, 11, 20)), date(2026, 11, 20), "lingxing_eta"),
        (dict(fc_code="LAX2T"), date(2026, 11, 20), "fallback"),
        (dict(fc_code="IND3"), date(2026, 11, 30), "fallback"),
        (dict(fc_code="PHL5S"), date(2026, 12, 20), "fallback"),
    ],
)
def test_every_arrival_tier(inputs, expected, source) -> None:
    got = r.arrival(r.ArrivalInputs(SHIP, **inputs))
    assert (got.date, got.source) == (expected, source)


def test_sail_tier_needs_a_known_voyage() -> None:
    got = r.arrival(
        r.ArrivalInputs(SHIP, channel="未知渠道", sail_actual=date(2026, 10, 5), fc_code="LAX2T")
    )
    assert got.source == "fallback"  # 航程不知道 → 不走开船这一档


def test_lingxing_eta_before_ship_date_is_ignored() -> None:
    got = r.arrival(r.ArrivalInputs(SHIP, lingxing_eta=date(2026, 9, 30), fc_code="LAX2T"))
    assert got.source == "fallback"


def test_unknown_region_uses_the_longest_east_coast_cycle() -> None:
    got = r.arrival(r.ArrivalInputs(SHIP, fc_code="NEW9X"))
    assert (got.date, got.source, got.region_unknown) == (
        date(2026, 12, 20),
        "fallback_unknown_region",
        True,
    )
    port = r.arrival(r.ArrivalInputs(SHIP, port_eta=date(2026, 11, 1), fc_code=None))
    assert (port.date, port.region_unknown) == (date(2026, 11, 13), True)


def test_region_from_channel_then_fc_state() -> None:
    assert r.region_of("洛杉矶海运", "PHL5S") == "west"
    assert r.region_of("某渠道", "PHL5S") == "east"
    assert r.region_of("某渠道", "ORD1s") == "central"  # FC 代码不分大小写
    assert r.region_of(None, None) is None
    assert r.port_to_delivery_days("COSCO", "west") == (7, False)  # 只走美西的渠道


def test_no_ship_date_and_nothing_else_means_no_arrival() -> None:
    assert r.arrival(r.ArrivalInputs(None)).source == "none"


@pytest.mark.parametrize(
    ("days", "seg"),
    [
        (-1, "overdue"),
        (0, "d0_15"),
        (15, "d0_15"),
        (16, "d16_30"),
        (30, "d16_30"),
        (31, "d31_60"),
        (60, "d31_60"),
        (61, "over_60"),
    ],
)
def test_segment_boundaries(days, seg) -> None:
    today = date(2026, 10, 20)
    assert r.segment(date.fromordinal(today.toordinal() + days), today) == seg
    assert r.segment(None, today) == "no_date"


def test_type_and_status_helpers() -> None:
    assert r.is_its("LAX2T") and not r.is_its("IND3")
    assert r.status_group("RECEIVING_IN_PROGRESS") == "receiving"
    assert r.status_group("PENDING_SHIPMENT_DETAILS") == "pending_details"
    assert r.status_group("AWAITING_DELIVERY") == "awaiting"
    assert r.status_group("CLOSED") == "closed"
    assert r.status_group("CANCELLED") == "cancelled"
    assert r.is_test_order("PMC-TEST-HK0000-20261012-STD") and not r.is_test_order(
        "PMC-ZZ0001-20261201-01"
    )
    snapshot = r.rules_snapshot()
    assert snapshot["fallback_days"] == {"west": 50, "central": 60, "east": 80}
    assert snapshot["saleable_after_arrival_days"] == 10
