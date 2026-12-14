"""分摊（纯函数，不碰数据库）：最大余数法，金额到分，Σ各份 = 总额（逐分相等）。

- 仓储费：按 WFS 仓储费报表里各 ItemID 的金额占比（主方案 §0.3）。
- 调拨费：按 WFS 费用明细同类型行的件数；没有 → 按该店当期各 ItemID 销售件数（并标注）。
- 评价加速器（方案 v0.8 §8.6 改写，导师回复 39）：本月新增评论数 × clamp(a + b × 售价, lo, hi)。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal

CENT = Decimal("0.01")
ZERO = Decimal("0")


def largest_remainder(total: Decimal, weights: Mapping[str, Decimal]) -> dict[str, Decimal]:
    """total 按 weights 分到分；权重 ≤ 0 的不分；全部 ≤ 0 返回空（调用方转待指定）。

    负总额（扣费）按绝对值分再带回符号，各份同号；余下的分按小数部分从大到小一分一分补，
    同样大按键排序，结果稳定（重算两次一样）。"""
    usable = {key: Decimal(w) for key, w in weights.items() if Decimal(w) > 0}
    if not usable or total == 0:
        return {} if not usable else {key: ZERO for key in sorted(usable)}
    sign = Decimal(1) if total > 0 else Decimal(-1)
    cents = int((abs(total) / CENT).to_integral_value(rounding=ROUND_DOWN))
    remainder_total = abs(total) - Decimal(cents) * CENT  # 总额本身不到分的尾数（4 位小数）
    weight_sum = sum(usable.values())
    shares: dict[str, int] = {}
    fractions: list[tuple[Decimal, str]] = []
    for key in sorted(usable):
        exact = Decimal(cents) * usable[key] / weight_sum
        floor = int(exact.to_integral_value(rounding=ROUND_DOWN))
        shares[key] = floor
        fractions.append((exact - floor, key))
    left = cents - sum(shares.values())
    for _, key in sorted(fractions, key=lambda item: (-item[0], item[1]))[:left]:
        shares[key] += 1
    out = {key: sign * Decimal(n) * CENT for key, n in shares.items()}
    if remainder_total:
        # 不到一分的尾数归最后一份（按键排序），保证 Σ = 总额
        last = sorted(out)[-1]
        out[last] += sign * remainder_total
    return out


@dataclass(frozen=True, slots=True)
class PriceFormula:
    """评价加速器单价系数（设置项 review_accelerator_price_formula；默认 5 / 0.25 / 10 / 30）。"""

    a: Decimal = Decimal("5")
    b: Decimal = Decimal("0.25")
    lo: Decimal = Decimal("10")
    hi: Decimal = Decimal("30")

    def factor(self, price: Decimal) -> Decimal:
        return min(self.hi, max(self.lo, self.a + self.b * price))


@dataclass(frozen=True, slots=True)
class Snapshot:
    item_id: str
    snapshot_date: date
    reviews_collected: int | None
    # 这份快照日的售价（快照日当天 UTC 结束前最近一次监控；终审 P1-02：每份快照用自己那天的价）
    price: Decimal | None = None


def month_snapshots(
    snapshots: Iterable[Snapshot], windows: Iterable[tuple[date, date]]
) -> list[Snapshot]:
    """本月算数的快照：快照日落在本月某个账单期 [起, 止] 内；
    同一商品同一周（ISO 周）只认快照日最新的一份；漏了一周就少那一周，不补、不估（导师回复 39）。
    按商品、快照日排序。"""
    spans = list(windows)

    def in_month(day: date) -> bool:
        return any(start <= day <= end for start, end in spans)

    latest: dict[tuple[str, int, int], Snapshot] = {}
    for snap in snapshots:
        if not in_month(snap.snapshot_date):
            continue
        year, week, _ = snap.snapshot_date.isocalendar()
        key = (snap.item_id, year, week)
        seen = latest.get(key)
        if seen is None or snap.snapshot_date > seen.snapshot_date:
            latest[key] = snap
    return sorted(latest.values(), key=lambda s: (s.item_id, s.snapshot_date))


def monthly_new_reviews(
    snapshots: Iterable[Snapshot], windows: Iterable[tuple[date, date]]
) -> dict[str, int]:
    """本月新增评论数：本月算数的每周快照「近 7 天新增」相加。"""
    totals: dict[str, int] = {}
    for snap in month_snapshots(snapshots, windows):
        totals[snap.item_id] = totals.get(snap.item_id, 0) + max(0, snap.reviews_collected or 0)
    return totals


@dataclass(frozen=True, slots=True)
class ReviewWeights:
    weights: dict[str, Decimal]
    basis: str  # reviews / sales / none
    price_missing: list[str]


def review_accelerator_weights(
    chosen: Iterable[Snapshot],
    enrolled_sales: Mapping[str, Decimal],
    formula: PriceFormula,
) -> ReviewWeights:
    """权重 = Σ（每份快照的新增评论数 × 这份快照日售价的系数）；
    系数 = clamp(a + b × 售价, lo, hi)（主方案 §8.6）。

    chosen 是 month_snapshots 选出的快照。有新增评论的快照取不到售价 → price_missing
    （整笔待指定，不估价、不按 0）；新增全 0 → 按报名商品当月销售额。"""
    with_reviews = [s for s in chosen if (s.reviews_collected or 0) > 0]
    if with_reviews:
        missing = sorted({s.item_id for s in with_reviews if s.price is None})
        if missing:
            return ReviewWeights({}, "none", missing)
        weights: dict[str, Decimal] = {}
        for snap in with_reviews:
            weight = Decimal(snap.reviews_collected or 0) * formula.factor(Decimal(snap.price))  # type: ignore[arg-type]
            weights[snap.item_id] = weights.get(snap.item_id, Decimal(0)) + weight
        return ReviewWeights(weights, "reviews", [])
    sales = {item: amount for item, amount in enrolled_sales.items() if amount > 0}
    if sales:
        return ReviewWeights(dict(sales), "sales", [])
    return ReviewWeights({}, "none", [])
