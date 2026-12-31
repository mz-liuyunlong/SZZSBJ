"""层一：一家店一个账单月（结算利润方案 v0.8 §4 第 1～9 步里不涉及人工的部分）。

入口 recalc_store_month：拿（店铺, 账单月）的事务级 advisory lock → 读数（sources）→ 计算（compute，
纯函数）→ 写表：内容没变不写新版本；层一不写公司级费用、纯利两列
（置空、data_gaps 记 pending_layer2），
写完往队列放一行「全店」行给层二（SP-3）。不提交，由调用方提交。

已结账的月：不改冻结数，算出来和表里不一样的写 fact_settlement_post_close_diffs（第 9 步）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from app.modules.fx_rates.reader import load_usd_cny_rates, usd_cny_rate_for
from app.modules.settlement_profit.models import (
    SettlementOrderAdjustment,
    SettlementPostCloseDiff,
    SettlementProfitItemMonth,
    SettlementReconcileStorePeriod,
    SettlementSetting,
    SettlementStoreMonthItem,
)
from app.modules.settlement_profit.order_review.calc import (
    load_bill_rows,
    load_settings,
    month_is_closed,
)
from app.modules.settlement_profit.store_month import fee_periods, sources
from app.modules.settlement_profit.store_month.allocate import PriceFormula, Snapshot
from app.modules.settlement_profit.store_month.calc_inputs import CALC_VERSION
from app.modules.settlement_profit.store_month.compute import (
    ORDER_COLUMNS,
    AdjustmentIn,
    OrderLineIn,
    PeriodIn,
    StoreMonthInputs,
    StoreMonthOut,
    WfsLineIn,
    compute,
    merge_period_items,
    store_line_key,
)
from app.modules.settlement_profit.store_month.review_rules import (
    initial_review_status,
    needs_review,
)

log = logging.getLogger(__name__)

REVIEWED: Final = frozenset({"first_passed", "final_passed", "rejected"})
CHANGED_AFTER_REVIEW: Final = "changed_after_review"


class StoreMonthBusy(Exception):  # noqa: N818 - 业务信号：这家店这个月正在被别人算或改
    code = "STORE_MONTH_RECALC_BUSY"


@dataclass(slots=True)
class StoreMonthResult:
    status: str  # calculated / unchanged / skipped_closed / no_period
    items_written: int = 0
    items_unchanged: int = 0
    items_deleted: int = 0
    store_items_written: int = 0
    reconcile_written: int = 0
    reconcile: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    post_close_diffs: int = 0
    # 上线统计（终审第 4 轮）：已审 → 待审、已审被删（应恒为 0）、
    # 已审标「不在账单里」、调整被自动作废
    reviewed_to_pending: int = 0
    reviewed_deleted: int = 0
    reviewed_marked_not_in_bill: int = 0
    adjustments_auto_revoked: int = 0


def lock_key(store_id: str, bill_month: date) -> int:
    digest = hashlib.sha256(f"store_month:{store_id}:{bill_month.isoformat()}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def try_lock(session: Session, store_id: str, bill_month: date) -> bool:
    """事务级锁（事务结束自动放）：层一、财务的人工操作（SP-2）拿同一把，不同时写。"""
    if session.get_bind().dialect.name != "postgresql":
        return True
    return bool(
        session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_key(store_id, bill_month)}
        )
    )


def _price_formula(session: Session, bill_month: date) -> PriceFormula:
    row = session.scalars(
        select(SettlementSetting)
        .where(
            SettlementSetting.setting_key == "review_accelerator_price_formula",
            SettlementSetting.effective_month <= bill_month,
        )
        .order_by(SettlementSetting.effective_month.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        return PriceFormula()
    value = row.value or {}
    try:
        return PriceFormula(
            a=Decimal(str(value.get("a", "5"))),
            b=Decimal(str(value.get("b", "0.25"))),
            lo=Decimal(str(value.get("lo", "10"))),
            hi=Decimal(str(value.get("hi", "30"))),
        )
    except (ArithmeticError, ValueError):
        log.warning("store_month: bad review_accelerator_price_formula, using defaults")
        return PriceFormula()


def _wfs_in(row: Any, approved: set[str]) -> WfsLineIn:
    return WfsLineIn(
        id=str(row.id),
        parent_id=str(row.parent_line_id) if row.parent_line_id else None,
        period_key=row.report_key,
        fee_type=row.fee_type,
        item_id=(row.item_id or "").strip(),
        quantity=row.quantity,
        amount_usd=row.effective_usd if row.report_key in approved else row.amount_usd,
    )


def load_inputs(session: Session, *, store_id: str, bill_month: date) -> StoreMonthInputs:
    settings = load_settings(session, bill_month=bill_month)
    archived = {}
    periods = sources.month_periods(
        session,
        archived=archived,
        store_id=store_id,
        bill_month=bill_month,
        cutoff_day=settings.bill_month_cutoff_day,
    )
    from app.modules.settlement_profit.store_month.wfs_gate import approved_periods

    wfs_snapshots: dict[str, str] = {}
    approved = approved_periods(
        session,
        store_id=store_id,
        bill_month=bill_month,
        periods=periods,
        fingerprints=wfs_snapshots,
    )
    rates = load_usd_cny_rates(session)
    keys = [p.key for p in periods]
    period_in = [
        PeriodIn(
            key=p.key,
            report_date=p.report_date,
            start=p.start,
            end=p.end,
            rate=usd_cny_rate_for(rates, p.report_date),
            walmart_payable=p.walmart_payable,
            line_count=p.line_count,
            reserves=p.reserves,
        )
        for p in periods
    ]
    lines = [
        OrderLineIn(
            line_key=line.line_key,
            period_key=line.period_key,
            item_id=line.item_id,
            msku=line.msku,
            sku=line.sku,
            owner_id=line.owner_id,
            line_kind=line.line_kind,
            quantity=line.quantity,
            amounts={column: getattr(line, column) for column in ORDER_COLUMNS},
            settlement_amount_usd=line.settlement_amount_usd,
            purchase_cny=line.purchase_cny,
            head_cny=line.head_cny,
            last_leg_cny=line.last_leg_cny,
            cost_total_cny=line.cost_total_cny,
            cost_total_usd=line.cost_total_usd,
        )
        for line in sources.order_lines(session, store_id=store_id, period_keys=keys)
    ]
    bill_rows = {
        p.key: load_bill_rows(
            session, source_account_ref=sources.SOURCE_REF, store_id=store_id, period_key=p.key
        )
        for p in periods
    }
    storage: dict[str, list[WfsLineIn]] = {}
    own = [
        _wfs_in(r, approved)
        for r in sources.wfs_lines(
            session, store_id=store_id, period_keys=keys, fee_source="storage"
        )
    ]
    for p in periods:
        mine = [line for line in own if line.period_key == p.key]
        storage[p.key] = mine
    windows = [(p.start, p.end) for p in periods if p.start and p.end]
    first = min((w[0] for w in windows), default=None)
    last = max((w[1] for w in windows), default=None)
    plan, sem = fee_periods.load(session, store_id, bill_rows, archived=archived)
    requested = set(plan.offsite)
    if plan.billing:
        requested.update(plan.billing.requested())
    ads = (
        sources.read_ads(session, store_id=store_id, start=min(requested), end=max(requested))
        if requested
        else sources.AdReports()
    )
    if plan.billing:
        plan.offsite = plan.billing.reconcile(plan.offsite, ads)
        ads.spend = [row for row in ads.spend if row[0] in plan.offsite]
        ads.store_only = [row for row in ads.store_only if row.day in plan.offsite]
    snaps = (
        sources.review_snapshots(session, store_id=store_id, start=first, end=last)
        if first and last
        else []
    )
    # 每份快照用自己快照日的售价（终审 P1-02）
    prices = sources.snapshot_prices(
        session, store_id=store_id, wanted={(s.item_id, s.snapshot_date) for s in snaps}
    )
    snapshots = [
        Snapshot(
            s.item_id,
            s.snapshot_date,
            s.reviews_collected,
            prices.get((s.item_id, s.snapshot_date)),
        )
        for s in snaps
    ]
    settlement = sources.wfs_lines(
        session, store_id=store_id, period_keys=keys, fee_source="settlement"
    )
    inbound = [
        r for r in fee_periods.inbound_lines(settlement, plan) if r.report_key not in approved
    ]
    if approved:
        # 审批启用期使用入库专报替代结算汇总，仅参与入库核对，不追加成本。
        inbound.extend(
            sources.wfs_lines(
                session, store_id=store_id, period_keys=sorted(approved), fee_source="inbound"
            )
        )
    from .offsite import bookings

    return StoreMonthInputs(
        store_id=store_id,
        bill_month=bill_month,
        offsite=bookings(session, store_id, bill_month, keys, lines),
        periods=period_in,
        order_lines=lines,
        bill_rows=bill_rows,
        wfs_snapshots=wfs_snapshots,
        settlement_wfs=[_wfs_in(r, approved) for r in settlement],
        storage_wfs=storage,
        inbound_wfs=[_wfs_in(r, approved) for r in inbound],
        fee_periods=plan,
        sem=sem,
        ads=ads.spend,
        ad_covered=ads.covered,
        ad_issues=ads.issues,
        ad_store_only=ads.store_only,
        snapshots=snapshots,
        price_formula=_price_formula(session, bill_month),
        adjustments=_active_adjustments(session, store_id=store_id, bill_month=bill_month),
    )


def _active_adjustments(session: Session, *, store_id: str, bill_month: date) -> list[AdjustmentIn]:
    """这家店这个月生效中的调整（SP-2）：指定商品、备注。

    调整立刻进计算，审核状态不影响（导师回复 44）。"""
    adj = SettlementOrderAdjustment
    rows = session.scalars(
        select(adj)
        .where(
            adj.store_id == store_id,
            adj.bill_month == bill_month,
            adj.status == "active",
            adj.kind.in_(("assign_item", "note")),
        )
        # 行锁、按 id 排序加锁（和审核一致，终审第 4 轮 P2-01）；计算用的顺序在下面另排
        .order_by(adj.id)
        .with_for_update()
    ).all()
    rows = sorted(rows, key=lambda row: (row.created_at, str(row.id)))
    return [
        AdjustmentIn(
            id=str(row.id),
            line_key=row.line_key,
            kind=row.kind,
            target_item_id=row.target_item_id,
            action=row.amount_field if row.kind == "note" else None,
        )
        for row in rows
    ]


# --------------------------------------------------------------------------- 写表


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value.normalize()) if value == value.to_integral() else str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in sorted(value.items())}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return value


def content_hash(values: dict[str, Any]) -> str:
    from .sample_allocation import SAMPLE_RULE_VERSION

    payload = json.dumps(
        {"v": CALC_VERSION, "sample_rule": SAMPLE_RULE_VERSION, **_jsonable(values)},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _item_line_key(store_id: str, bill_month: date, item_id: str | None, msku: str | None) -> str:
    target = f"item:{item_id}" if item_id else f"msku:{msku}"
    return f"{store_id}|{bill_month.isoformat()}|{target}"[:320]


class PeriodRecalcError(ValueError):
    """目标账期失效，或无法保证未选账期的数据保持不变。"""


def _restrict_period(
    session: Session,
    store_id: str,
    bill_month: date,
    inputs: StoreMonthInputs,
    out: StoreMonthOut,
    period_key: str,
) -> None:
    model = SettlementReconcileStorePeriod
    saved = {
        r.period_key: r
        for r in session.scalars(
            select(model)
            .where(model.store_id == store_id, model.bill_month == bill_month)
            .with_for_update()
        )
    }
    fresh = {r.period_key: r.values["detail"] for r in out.reconcile}
    if set(saved) - set(fresh) or any(r.frozen_at is not None for r in saved.values()):
        raise PeriodRecalcError("STORE_MONTH_BASE_REQUIRED")
    details = {period_key: fresh[period_key]}
    for pk, new in fresh.items():
        if pk == period_key:
            continue
        old = saved[pk].detail if pk in saved else {}
        prior = old.get("period_rollup_v1") or {}
        # 跨期归属改变时不能只更新一边，否则可能重复扣费或漏扣。
        if (
            not isinstance(old.get("period_items_v1"), list)
            or len(prior.get("meta", [])) != len(old["period_items_v1"])
            or old.get("offsite_v1") != new.get("offsite_v1")
            or old.get("wfs_snapshot") != new.get("wfs_snapshot")
            or old.get("period_dates") != new["period_dates"]
            or any(prior.get(k) != new["period_rollup_v1"][k] for k in ("sem_days", "ad_days"))
        ):
            raise PeriodRecalcError("STORE_MONTH_BASE_REQUIRED")
        details[pk] = old
    if len(details) > 1:
        out.items = merge_period_items(inputs.periods, details)
    out.reconcile = [r for r in out.reconcile if r.period_key == period_key]
    out.store_items = [r for r in out.store_items if r.period_key == period_key]


def recalc_store_month(
    session: Session,
    *,
    store_id: str,
    bill_month: date,
    now: datetime | None = None,
    lock: bool = True,
    enqueue_layer2: bool = True,
    period_key: str | None = None,
) -> StoreMonthResult:
    if bill_month.day != 1:
        raise ValueError("bill_month must be the first day of a month")
    if lock and not try_lock(session, store_id, bill_month):
        raise StoreMonthBusy(store_id)
    at = now or datetime.now(UTC)
    inputs = load_inputs(session, store_id=store_id, bill_month=bill_month)
    closed = month_is_closed(session, store_id=store_id, bill_month=bill_month)
    if period_key is not None:
        if closed:
            return StoreMonthResult(status="skipped_closed")
        if period_key not in {p.key for p in inputs.periods}:
            raise PeriodRecalcError("STORE_MONTH_PERIOD_INVALID")
    if not inputs.periods:
        if closed:
            return StoreMonthResult(status="skipped_closed")
        result = StoreMonthResult(status="no_period")
        result.items_deleted = _clear_month(session, store_id, bill_month, at, result)
        return result
    if not closed:
        for existing in session.scalars(
            select(SettlementReconcileStorePeriod).where(
                SettlementReconcileStorePeriod.store_id == store_id,
                SettlementReconcileStorePeriod.bill_month == bill_month,
            )
        ):
            if existing.frozen_at is not None:
                return StoreMonthResult(status="skipped_closed")
            old = (existing.detail or {}).get("offsite_v1") or {}
            fresh = inputs.offsite.get(existing.period_key)
            if (
                fresh
                and fresh["issues"]
                and old.get("items")
                and (old.get("sources") != fresh["sources"] or old.get("items") != fresh["items"])
            ):
                raise PeriodRecalcError("OFFSITE_SOURCE_INCOMPLETE")
    out = compute(inputs)

    from .sample_allocation import apply_samples

    apply_samples(session, store_id, bill_month, out, period_key is not None)
    for rec in out.reconcile:
        if rec.period_key in inputs.wfs_snapshots:
            rec.values["detail"]["wfs_snapshot"] = inputs.wfs_snapshots[rec.period_key]
    if closed:
        diffs = _post_close_diffs(session, store_id, bill_month, out, at)
        return StoreMonthResult(
            status="skipped_closed", post_close_diffs=diffs, warnings=out.warnings
        )
    if period_key is not None:
        _restrict_period(session, store_id, bill_month, inputs, out, period_key)
    result = _write(session, store_id, bill_month, out, at, period_key)
    if enqueue_layer2 and result.status != "unchanged":
        # 商品行、店铺合计单列项、对平行任一有变，都给层二放「全店」行
        # （层二会用店铺级的待指定和单列金额）
        from app.modules.settlement_profit.store_month.recalc_queue import enqueue_all_stores

        enqueue_all_stores(session, bill_month=bill_month, reason="layer1_changed", now=at)
    for warning in out.warnings:
        log.warning("store_month %s %s: %s", store_id, bill_month, warning)
    return result


def _clear_month(
    session: Session, store_id: str, bill_month: date, at: datetime, result: StoreMonthResult
) -> int:
    """这个月没有期了（分界日改了 / 账单撤了）：商品行、对平行删掉没冻结的；店铺级项目和
    「不在账单里」走同一条路（终审第 4 轮 P1-02）——审过的保留并标记，没审过的删，挂着的调整作废。"""
    removed = 0
    for model in (SettlementProfitItemMonth, SettlementReconcileStorePeriod):
        deleted = session.execute(
            delete(model).where(
                model.store_id == store_id,
                model.bill_month == bill_month,
                model.frozen_at.is_(None),
            )
        )
        removed += deleted.rowcount or 0
    item = SettlementStoreMonthItem
    rows = session.scalars(
        select(item)
        .where(item.store_id == store_id, item.bill_month == bill_month, item.frozen_at.is_(None))
        .order_by(item.id)
        .with_for_update()
    ).all()
    removed += _retire_store_items(session, list(rows), at, result)
    session.flush()
    return removed


def _write(
    session: Session,
    store_id: str,
    bill_month: date,
    out: StoreMonthOut,
    at: datetime,
    period_key: str | None = None,
) -> StoreMonthResult:
    result = StoreMonthResult(status="calculated", warnings=out.warnings)
    profit = SettlementProfitItemMonth
    existing = {
        (row.item_id, row.msku if row.item_id is None else None): row
        for row in session.scalars(
            select(profit).where(profit.store_id == store_id, profit.bill_month == bill_month)
        ).all()
    }
    seen: set[tuple[str | None, str | None]] = set()
    for item in out.items:
        key = (item.item_id, item.msku if item.item_id is None else None)
        seen.add(key)
        values = dict(item.values)
        # An omitted fee (including a revocation) must clear any prior deduction.
        values.setdefault("sample_fee_usd", Decimal(0))
        values.setdefault("sample_fee_cny", Decimal(0))
        values["msku"] = item.msku
        digest = content_hash(values)
        row = existing.get(key)
        if row is not None and row.content_hash == digest:
            result.items_unchanged += 1
            continue
        if row is None:
            row = profit(
                store_id=store_id, item_id=item.item_id, bill_month=bill_month, calc_version=0
            )
            session.add(row)
        for name, value in values.items():
            setattr(row, name, value)
        row.calc_version = (row.calc_version or 0) + 1
        row.content_hash = digest
        row.updated_at = at
        result.items_written += 1
    for key, row in existing.items():
        if key not in seen and row.frozen_at is None:
            session.delete(row)
            result.items_deleted += 1

    result.store_items_written = _write_store_items(
        session, store_id, bill_month, out, at, result, period_key
    )
    result.reconcile, result.reconcile_written = _write_reconcile(
        session, store_id, bill_month, out, at, period_key
    )
    session.flush()
    if not (
        result.items_written
        or result.items_deleted
        or result.store_items_written
        or result.reconcile_written
    ):
        result.status = "unchanged"
    return result


# 已审项目在重算里不在账单里了：行保留（审核结果留痕）、加这个原因；照订单审核
NOT_IN_BILL: Final = "not_in_bill"
# 调整失效原因 / 操作人：对应的店铺级项目在重算里没了（被删或标「不在账单里」）
SOURCE_REMOVED: Final = "source_removed"
SOURCE_REMOVED_ACTOR: Final = "system:recalc"
# 审核依据（终审第 3 轮）：只有这些变了，已审项目才回到待审；计算版本、备注、原因、汇率不算
REVIEW_BASIS: Final = (
    "amount_usd",
    "transaction_type",
    "allocation_method",
    "allocation",
    "assign_status",
    "reviewable",
)


def _norm(value: Any) -> Any:
    """照订单审核 review_hash_of 的归一：库里 7.20000000 和算出来的 7.2 是同一个数。"""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value else "0"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _norm(v) for k, v in sorted(value.items())}
    if isinstance(value, list | tuple):
        return [_norm(v) for v in value]
    if isinstance(value, bool | int | str):
        return value
    return str(value)


def _amounts(allocation: Any) -> dict[str, Any]:
    """分摊结果按数值比：库里存的是字符串（"1.5000"），算出来的是 Decimal（1.5）。"""
    out: dict[str, Any] = {}
    for key, value in (allocation or {}).items():
        try:
            out[str(key)] = Decimal(str(value))
        except (ArithmeticError, ValueError):
            out[str(key)] = value
    return out


def store_review_hash(values: dict[str, Any]) -> str:
    """店铺级项目的审核依据指纹（不含 CALC_VERSION）：分摊按商品排序、数字归一后再算。"""
    values = {**values, "allocation": _amounts(values.get("allocation"))}
    payload = {name: _norm(values.get(name)) for name in REVIEW_BASIS}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def stored_store_review_hash(row: Any) -> str:
    """用库里这一行现有的值算审核依据指纹（照订单审核 stored_review_hash）：老行没存指纹时，
    拿它和新算的比，金额变了照样回到待审（终审第 4 轮 P1-03）；
    审核动作也用它记下「审的是哪份依据」。"""
    return store_review_hash(
        {
            "amount_usd": row.amount_usd,
            "transaction_type": row.transaction_type,
            "allocation_method": row.allocation_method,
            "allocation": row.allocation or {},
            "assign_status": row.assign_status,
            "reviewable": needs_review(row.source_kind),
        }
    )


def _visible(row: Any) -> dict[str, Any]:
    """页面上看得到的值（不含计算版本）：变了才 version +1，免得开着的页面无故报「数据已变化」。"""
    return {
        "period_key": row.period_key,
        "transaction_type": row.transaction_type,
        "amount_usd": _norm(row.amount_usd),
        "amount_cny": _norm(row.amount_cny),
        "fx_rate": _norm(row.fx_rate),
        "fx_status": row.fx_status,
        "allocation_method": row.allocation_method,
        "allocation": _norm(row.allocation or {}),
        "notes": sorted(row.notes or []),  # 只比内容不比顺序（FU-10）
        "reasons": sorted(row.reasons or []),
        "assign_status": row.assign_status,
        "review_status": row.review_status,
    }


def _retire_store_items(
    session: Session, rows: list[Any], at: datetime, result: StoreMonthResult
) -> int:
    """店铺级项目不在账单里了（这一期没了，或整月没有账期）——两条路共用（终审第 4 轮 P1-02）：
    审过的保留、标 not_in_bill、version + 1（已标过的不再动）；没审过的删；
    挂在这些行上的生效中调整同一事务作废（source_removed）。
    原则：调整只在它挂的那一行的账单来源真的没了时才自动作废；行还在、只是分摊方式变了，不作废。"""
    touched = 0
    gone: list[str] = []
    for row in rows:
        if row.review_status in REVIEWED:
            if NOT_IN_BILL in (row.reasons or []):
                continue
            row.reasons = sorted({*(row.reasons or []), NOT_IN_BILL})
            row.version = (row.version or 1) + 1
            row.updated_at = at
            result.reviewed_marked_not_in_bill += 1
        else:
            if row.review_status in REVIEWED:  # 结构上走不到；以后改条件也能被统计到（FU-12）
                result.reviewed_deleted += 1
            session.delete(row)
        gone.append(row.line_key)
        touched += 1
    if gone:
        adj = SettlementOrderAdjustment
        revoked = session.execute(
            update(adj)
            .where(adj.line_key.in_(gone), adj.status == "active")
            .values(
                status="revoked",
                review_status="revoked",
                revoked_by=SOURCE_REMOVED_ACTOR,
                revoked_at=at,
                revoke_reason=SOURCE_REMOVED,
                version=adj.version + 1,
                updated_at=at,
            )
            .execution_options(synchronize_session="fetch")
        )
        result.adjustments_auto_revoked += revoked.rowcount or 0
    return touched


def _write_store_items(
    session: Session,
    store_id: str,
    bill_month: date,
    out: StoreMonthOut,
    at: datetime,
    result: StoreMonthResult,
    period_key: str | None = None,
) -> int:
    """三层判断（终审第 3 轮）：
    - content_hash（含 CALC_VERSION）变了 → 重写这一行、calc_version + 1；
    - 页面看得到的值变了 → version + 1（仅计算版本变、值全一样 → 不加）；
    - review_hash（审核依据）变了且原来已审 → 回到待审、标「审核后数据有变」；
      老行 review_hash 为空 → 只补指纹、不改审核状态。
    不在账单里的项目：审过的保留并标 not_in_bill，没审过的删；
    两种情况挂在上面的生效中调整都失效。"""
    model = SettlementStoreMonthItem
    scope = [model.period_key == period_key] if period_key is not None else []
    existing = {
        (row.source_kind, row.source_ref): row
        for row in session.scalars(
            # 行锁、按 id 排序（和审核加锁顺序一致，终审第 4 轮 P2-01）
            select(model)
            .where(model.store_id == store_id, model.bill_month == bill_month, *scope)
            .order_by(model.id)
            .with_for_update()
        ).all()
    }
    written = 0
    seen = set()
    amount_changed: list[str] = []  # 金额变了的店铺级项目（line_key），它们生效中的调整要加版本
    for item in out.store_items:
        key = (item.source_kind, item.source_ref)
        seen.add(key)
        values = {
            "period_key": item.period_key,
            "transaction_type": item.transaction_type,
            "amount_usd": item.amount_usd,
            "amount_cny": item.amount_cny,
            "fx_rate": item.fx_rate,
            "fx_status": "final" if item.fx_rate is not None else "missing",
            "allocation_method": item.allocation_method,
            "allocation": item.allocation,
            "notes": item.notes,
        }
        reviewable = needs_review(item.source_kind)
        # 「是否要审」进 hash：SP-1 写入的 pending 仓储费 / 其他 WFS 服务费，
        # 金额不变也会在重算时改成 auto（SP-2 方案审核 P2-1）
        digest = content_hash(
            {
                **values,
                "reasons": item.reasons,
                "assign_status": item.assign_status,
                "reviewable": reviewable,
            }
        )
        basis = store_review_hash(
            {**values, "assign_status": item.assign_status, "reviewable": reviewable}
        )
        row = existing.get(key)
        if (
            row is not None
            and row.content_hash == digest
            and row.review_hash is not None
            and NOT_IN_BILL not in (row.reasons or [])
        ):
            continue
        reasons = list(item.reasons)
        if row is None:
            row = model(
                store_id=store_id,
                bill_month=bill_month,
                source_kind=item.source_kind,
                source_ref=item.source_ref,
                line_key=store_line_key(store_id, bill_month, item.source_kind, item.source_ref),
                calc_version=0,
                version=1,
                review_status=initial_review_status(item.source_kind),
            )
            session.add(row)
            before = None
        else:
            before = _visible(row)
            if row.amount_usd is not None and _norm(row.amount_usd) != _norm(item.amount_usd):
                amount_changed.append(row.line_key)
            # 老行没存指纹：用库里原有的值现算旧指纹再比（不再「指纹为空就当没变」）
            basis_changed = (row.review_hash or stored_store_review_hash(row)) != basis
            if not reviewable:
                row.review_status = "auto"  # 不要审的种类一律 auto（审核状态归一）
            elif row.review_status == "auto":
                row.review_status = "pending"
            elif row.review_status in REVIEWED and basis_changed:
                # 已审的项目审核依据变了：标「审核后数据有变」、回到待审（照订单审核）
                reasons.append(CHANGED_AFTER_REVIEW)
                row.review_status = "pending"
                result.reviewed_to_pending += 1
            elif row.review_status == "pending" and CHANGED_AFTER_REVIEW in (row.reasons or []):
                reasons.append(CHANGED_AFTER_REVIEW)  # 还没重审：标记留着
        for name, value in values.items():
            setattr(row, name, value)
        row.fx_month = bill_month if item.fx_rate is not None else None
        row.reasons = sorted(set(reasons))
        row.assign_status = item.assign_status
        row.review_hash = basis
        if row.content_hash != digest:
            row.calc_version = (row.calc_version or 0) + 1
            row.content_hash = digest
        if before is not None and _visible(row) != before:
            row.version = (row.version or 1) + 1
        row.updated_at = at
        written += 1
    left = [row for key, row in existing.items() if key not in seen and row.frozen_at is None]
    written += _retire_store_items(session, left, at, result)
    adj = SettlementOrderAdjustment
    if amount_changed:
        # 调整对应那一笔的金额变了：调整的版本也 +1，按旧版本审这条调整会被拒（终审 P1）
        session.execute(
            update(adj)
            .where(adj.line_key.in_(amount_changed), adj.status == "active")
            .values(version=adj.version + 1, updated_at=at)
            .execution_options(synchronize_session="fetch")
        )
    return written


def _write_reconcile(
    session: Session,
    store_id: str,
    bill_month: date,
    out: StoreMonthOut,
    at: datetime,
    period_key: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """写每期对平行；返回（摘要, 改了几行——含新增、更新、删除）。"""
    model = SettlementReconcileStorePeriod
    scope = [model.period_key == period_key] if period_key is not None else []
    existing = {
        row.period_key: row
        for row in session.scalars(
            select(model).where(model.store_id == store_id, model.bill_month == bill_month, *scope)
        ).all()
    }
    summary = []
    keys = set()
    written = 0
    for rec in out.reconcile:
        keys.add(rec.period_key)
        digest = content_hash(rec.values)
        summary.append(
            {
                "period_key": rec.period_key,
                "status": rec.values["status"],
                "diff_usd": str(rec.values["diff_usd"]),
            }
        )
        row = existing.get(rec.period_key)
        if row is None:
            # 期换了账单月（改分界日）：同一期的旧行在别的月，先删掉
            session.execute(
                delete(model).where(
                    model.store_id == store_id,
                    model.period_key == rec.period_key,
                    model.frozen_at.is_(None),
                )
            )
            row = model(
                store_id=store_id, period_key=rec.period_key, bill_month=bill_month, calc_version=0
            )
            session.add(row)
        elif row.content_hash == digest:
            continue
        for name, value in rec.values.items():
            setattr(row, name, value)
        row.calc_version = (row.calc_version or 0) + 1
        row.content_hash = digest
        row.updated_at = at
        written += 1
    for key, row in existing.items():
        if key not in keys and row.frozen_at is None:
            session.delete(row)
            written += 1
    return summary, written


def _post_close_diffs(
    session: Session, store_id: str, bill_month: date, out: StoreMonthOut, at: datetime
) -> int:
    """已结账：冻结的商品行和这次算出来的比，不一样就记一条差异，不改冻结数。

    - 同一行的差异和上一次记的一样就不再记（全量脚本重跑、页面多点几次重算不会一条条叠加）；
    - 冻结里有、这次算出来没有的商品行也记一条（新值为空）。
    """
    profit = SettlementProfitItemMonth
    frozen = {
        (row.item_id, row.msku if row.item_id is None else None): row
        for row in session.scalars(
            select(profit).where(profit.store_id == store_id, profit.bill_month == bill_month)
        ).all()
    }
    diff = SettlementPostCloseDiff
    last: dict[str, SettlementPostCloseDiff] = {}
    for rec in session.scalars(
        select(diff)
        .where(diff.store_id == store_id, diff.bill_month == bill_month)
        .order_by(diff.line_key, diff.detected_at.desc())
    ).all():
        last.setdefault(rec.line_key, rec)
    watched = ("settlement_profit_usd", "settlement_profit_cny", "sales_usd", "cost_total_usd")

    def frozen_values(row: SettlementProfitItemMonth | None) -> dict[str, Any]:
        return {name: _jsonable(getattr(row, name)) for name in watched} if row is not None else {}

    count = 0

    def record(line_key: str, row: SettlementProfitItemMonth | None, new: dict[str, Any]) -> None:
        nonlocal count
        old = frozen_values(row)
        if row is not None and old == new:
            return
        previous = last.get(line_key)
        if previous is not None and previous.old_values == old and previous.new_values == new:
            return  # 和上一次记的差异一样
        session.add(
            diff(
                store_id=store_id,
                bill_month=bill_month,
                line_key=line_key,
                detected_at=at,
                frozen_calc_version=(row.frozen_calc_version or row.calc_version) if row else 0,
                new_calc_version=None,
                old_values=old,
                new_values=new,
            )
        )
        count += 1

    seen: set[tuple[str | None, str | None]] = set()
    for item in out.items:
        key = (item.item_id, item.msku if item.item_id is None else None)
        seen.add(key)
        row = frozen.get(key)
        values = dict(item.values)
        values["msku"] = item.msku
        if row is not None and row.content_hash == content_hash(values):
            continue
        record(
            _item_line_key(store_id, bill_month, item.item_id, item.msku),
            row,
            {name: _jsonable(values.get(name)) for name in watched},
        )
    for key, row in frozen.items():
        if key not in seen:
            # 冻结里有、这次算出来没有：新值为空
            record(_item_line_key(store_id, bill_month, row.item_id, row.msku), row, {})
    return count
