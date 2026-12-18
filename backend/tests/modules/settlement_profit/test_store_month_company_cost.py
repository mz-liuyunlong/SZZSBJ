"""SP-3a 层二纯函数：公司级费用按天归账单月、分摊到商品、纯利（测试用固定额，手算对照）。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

from app.modules.settlement_profit.order_review.rules import bill_month_of
from app.modules.settlement_profit.store_month.company_cost import (
    CALENDAR_MONTH_OPEN,
    JOURNAL_CNY_MISSING,
    JOURNAL_NOT_FINAL,
    NO_OWNER,
    SETTINGS_INVALID,
    SETTINGS_MISSING,
    AllocationSettings,
    CostLineIn,
    RowIn,
    allocate_company_cost,
    bill_month_total,
    month_costs,
    net_profit,
    parse_settings,
)

OCT, NOV, DEC = date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)
ENT = frozenset({"e1"})


def by5(day: date) -> date:
    return bill_month_of(day, 5)


def settings(fixed: str = "100", excluded: tuple[str, ...] = ()) -> AllocationSettings:
    return AllocationSettings(D(fixed), frozenset(excluded), ENT)


def test_only_company_categories_entities_and_final_reviewed_lines_count():
    lines = [
        CostLineIn(date(2026, 10, 10), "e1", "G01", "ok2", D("100")),
        CostLineIn(date(2026, 10, 11), "e1", "F02", "ok2", D("50")),
        CostLineIn(date(2026, 10, 12), "e1", "G02", "ok2", D("-10")),  # 退回冲减
        CostLineIn(date(2026, 10, 12), "e2", "G01", "ok2", D("999")),  # 别的主体
        CostLineIn(date(2026, 10, 12), "e1", "X01", "ok2", D("999")),  # 剔除类
        CostLineIn(date(2026, 10, 12), "e1", "T01", "ok2", D("999")),  # 往来
        CostLineIn(date(2026, 10, 12), "e1", "G01", "ok1", D("999")),  # 没二审完
        CostLineIn(date(2026, 10, 12), "e1", "G01", "ok2", None),  # 缺人民币
    ]
    costs = month_costs(lines, ENT)
    assert costs.by_month == {OCT: D("140")} and costs.g_by_month == {OCT: D("90")}
    assert costs.not_final == 1 and costs.cny_missing == 1


def test_a_natural_month_is_split_by_days_between_two_bill_months_to_the_cent():
    # 10 月 31 天：1～5 日归 9 月，6～31 日（26 天）归 10 月；11 月 1～5 日归 10 月
    costs = month_costs(
        [
            CostLineIn(date(2026, 10, 2), "e1", "G01", "ok2", D("310")),
            CostLineIn(date(2026, 11, 20), "e1", "F01", "ok2", D("300")),
        ],
        ENT,
    )
    total = bill_month_total(OCT, costs, by5, today=date(2027, 1, 1))
    assert total.total_cny == D("260") + D("50")  # 310 × 26/31 + 300 × 5/30
    assert total.g_cny == D("260") and total.f_cny == D("50")
    sep = bill_month_total(date(2026, 9, 1), costs, by5, today=date(2027, 1, 1))
    nov = bill_month_total(NOV, costs, by5, today=date(2027, 1, 1))
    assert sep.total_cny + total.total_cny + nov.total_cny == D("610")  # 不重不漏、逐分相等
    assert total.provisional == []


def test_odd_cents_still_add_up_across_bill_months():
    costs = month_costs([CostLineIn(date(2026, 10, 9), "e1", "G01", "ok2", D("100.01"))], ENT)
    parts = [
        bill_month_total(m, costs, by5, date(2027, 1, 1)).total_cny for m in (date(2026, 9, 1), OCT)
    ]
    assert sum(parts) == D("100.01") and all(p == p.quantize(D("0.01")) for p in parts)


def test_each_day_belongs_to_exactly_one_bill_month_across_a_cutoff_change():
    """分界日从 5 改到 10、生效月 2026-11：

    先按 5 号猜月，再取猜出那个月生效的分界日（同 full_recalc）。"""

    def cutoff_of(month: date) -> int:
        return 10 if month >= NOV else 5

    def day_month(day: date) -> date:
        return bill_month_of(day, cutoff_of(bill_month_of(day, 5)))

    days = [date(2026, 10, 22) + timedelta(days=i) for i in range(31)]  # 10-22 ～ 11-21
    months = [day_month(d) for d in days]
    # 按日期往后，所属账单月只会前进一次（10 月 → 11 月），不会来回跳
    switch = [i for i in range(1, len(days)) if months[i] != months[i - 1]]
    assert len(switch) == 1 and days[switch[0]] == date(2026, 11, 11)
    assert set(months) == {OCT, NOV}
    # 一笔落在交界期的费用，切给 10 月、11 月两段之和逐分相等
    costs = month_costs([CostLineIn(date(2026, 11, 3), "e1", "G01", "ok2", D("300.01"))], ENT)
    split = [bill_month_total(m, costs, day_month, date(2027, 1, 1)).total_cny for m in (OCT, NOV)]
    assert split == [D("100.00"), D("200.01")] and sum(split) == D("300.01")


def test_open_calendar_month_or_unreviewed_lines_make_the_month_provisional():
    lines = [
        CostLineIn(date(2026, 10, 10), "e1", "G01", "ok2", D("100")),
        CostLineIn(date(2026, 10, 11), "e1", "G01", "ok1", D("1")),
        CostLineIn(date(2026, 10, 11), "e1", "G01", "ok2", None),
    ]
    costs = month_costs(lines, ENT)
    # 今天 11 月 3 日：10 月账单月要用 11 月 1～5 日，11 月还没过完
    total = bill_month_total(OCT, costs, by5, today=date(2026, 11, 3))
    assert total.provisional == sorted(
        [CALENDAR_MONTH_OPEN, JOURNAL_NOT_FINAL, JOURNAL_CNY_MISSING]
    )
    assert total.not_final == 1 and total.cny_missing == 1


def test_three_owners_fixed_amount_then_sales_share_then_items_hand_checked():
    # C = 1000，F = 100，N = 3（a、b、c），R = 700，只在 a、b、c 之间按 400 : 200 : 100 分；
    # 没有负责人的商品不分（Rocky 2026-12-18）
    rows = [
        RowIn("a1", "a", D("300")),
        RowIn("a2", "a", D("100")),
        RowIn("b1", "b", D("200")),
        RowIn("c1", "c", D("100")),
        RowIn("x1", None, D("100")),
    ]
    out = allocate_company_cost(D("1000"), rows, settings("100"))
    assert out.owner_count == 3 and out.remainder_cny == D("700")
    groups = {g.owner_id: (g.sales_usd, g.allocated_cny) for g in out.groups}
    assert groups == {
        "a": (D("400"), D("500")),
        "b": (D("200"), D("300")),
        "c": (D("100"), D("200")),
        NO_OWNER: (D("100"), D("0")),
    }
    assert out.by_row == {
        "a1": D("375"),
        "a2": D("125"),
        "b1": D("300"),
        "c1": D("200"),
        "x1": D("0"),
    }
    assert sum(out.by_row.values()) == D("1000")


def test_negative_remainder_is_split_too_and_excluded_owner_gets_zero():
    rows = [RowIn("a1", "a", D("100")), RowIn("b1", "b", D("300")), RowIn("z1", "z", D("500"))]
    out = allocate_company_cost(D("100"), rows, settings("100", excluded=("z",)))
    # N = 2（z 剔除），R = 100 − 200 = −100，按 100 : 300 分 = −25 / −75
    assert out.owner_count == 2 and out.remainder_cny == D("-100")
    assert out.by_row == {"a1": D("75"), "b1": D("25"), "z1": D("0")}
    assert sum(out.by_row.values()) == D("100")


def test_rows_with_no_or_negative_sales_get_no_weight():
    rows = [RowIn("a1", "a", D("100")), RowIn("a2", "a", D("-50")), RowIn("b1", "b", D("0"))]
    out = allocate_company_cost(D("300"), rows, settings("100"))
    assert out.owner_count == 1  # b 合计 0 不计 N
    assert out.by_row == {"a1": D("300"), "a2": D("0"), "b1": D("0")}


def test_without_owners_nothing_is_allocated_and_it_is_recorded():
    out = allocate_company_cost(D("10"), [RowIn("x1", None, D("1"))], settings("100"))
    assert out.by_row == {"x1": D("0")} and out.owner_count == 0
    assert out.gaps == ["company_cost_no_sales"]


def test_settings_missing_or_invalid():
    ok = {"fixed_cny": "100", "excluded_owner_ids": ["o1"]}
    ents = {"entities": ["e1"]}
    parsed, gap = parse_settings(ok, ents)
    assert gap is None and parsed == AllocationSettings(D("100"), frozenset({"o1"}), ENT)
    assert parse_settings(None, ents) == (None, SETTINGS_MISSING)
    assert parse_settings(ok, None) == (None, SETTINGS_MISSING)
    for bad in (
        {"fixed_cny": 100, "excluded_owner_ids": []},
        {"fixed_cny": "abc", "excluded_owner_ids": []},
        {"fixed_cny": "-1", "excluded_owner_ids": []},
        {"excluded_owner_ids": []},
        {"fixed_cny": "1", "excluded_owner_ids": [1]},
    ):
        assert parse_settings(bad, ents) == (None, SETTINGS_INVALID)
    assert parse_settings(ok, {"entities": []}) == (None, SETTINGS_INVALID)


def test_net_profit_is_empty_without_fx():
    assert net_profit(D("500"), D("120")) == D("380")
    assert net_profit(None, D("120")) is None
