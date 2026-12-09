"""订单审核重算的投递与恢复：空范围不投递、账单同步按店铺入队、踢任务失败不抛出、
扫到上限或仍有待算再踢一次、Beat sweep 只在有待算时扫。不连 broker、不连库。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from app.celery_app import INTEGRATION_QUEUE
from app.modules.settlement_profit import tasks
from app.modules.settlement_profit.order_review.recalc_queue import DrainResult
from app.modules.settlement_profit.order_review.recalc_scope import AffectedKeys


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        return None


def test_empty_store_scope_never_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("empty scope must not reach the queue or the broker")

    monkeypatch.setattr(tasks, "get_session_factory", forbidden)
    monkeypatch.setattr(tasks.order_review_recalc_task, "apply_async", forbidden)
    assert tasks.dispatch_order_review_recalc((), reason="walmart_bill_sync") is False
    assert tasks.dispatch_order_review_recalc(["", ""], reason="walmart_bill_sync") is False


def test_bill_sync_enqueues_periods_of_synced_stores_then_kicks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    seen: dict[str, Any] = {}
    calls: list[dict[str, Any]] = []

    def periods(_session: Any, *, source_account_ref: str, store_ids: list[str]) -> Any:
        seen["stores"] = store_ids
        return [("a", "2026-11-03"), ("b", "2026-11-03")]

    def enqueue(_session: Any, *, source_account_ref: str, pairs: Any, reason: str) -> int:
        seen["pairs"] = list(pairs)
        seen["reason"] = reason
        return 2

    monkeypatch.setattr(tasks, "get_session_factory", lambda: lambda: session)
    monkeypatch.setattr(tasks, "periods_for_recalc", periods)
    monkeypatch.setattr(tasks, "enqueue", enqueue)
    monkeypatch.setattr(
        tasks.order_review_recalc_task, "apply_async", lambda **kw: calls.append(kw)
    )
    assert tasks.dispatch_order_review_recalc(["b", "a", "", "a"], reason="walmart_bill_sync")
    assert seen == {
        "stores": ["a", "b"],
        "pairs": [("a", "2026-11-03"), ("b", "2026-11-03")],
        "reason": "walmart_bill_sync",
    }
    assert session.commits == 1
    assert calls == [
        {
            "kwargs": {"reason": "walmart_bill_sync"},
            "queue": INTEGRATION_QUEUE,
            "routing_key": INTEGRATION_QUEUE,
        }
    ]


def test_bill_sync_with_changed_periods_enqueues_only_those(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重算修复 P0-01：账单同步给了变了的期，只入队其中的期（且仍限 2026-10-01 起、有明细）；
    变了的期为空就不碰数据库、不投递。"""
    session = FakeSession()
    seen: dict[str, Any] = {}

    def periods(_session: Any, *, source_account_ref: str, store_ids: list[str]) -> Any:
        return [("a", "2026-11-03"), ("a", "2026-11-17"), ("b", "2026-11-03")]

    def enqueue(_session: Any, *, source_account_ref: str, pairs: Any, reason: str) -> int:
        seen["pairs"] = list(pairs)
        return len(seen["pairs"])

    monkeypatch.setattr(tasks, "get_session_factory", lambda: lambda: session)
    monkeypatch.setattr(tasks, "periods_for_recalc", periods)
    monkeypatch.setattr(tasks, "enqueue", enqueue)
    monkeypatch.setattr(tasks.order_review_recalc_task, "apply_async", lambda **kw: None)
    changed = [("a", "2026-11-17"), ("a", "2026-09-01"), ("c", "2026-11-03")]
    assert tasks.dispatch_order_review_recalc(
        ["a", "b"], reason="walmart_bill_sync", periods=changed
    )
    assert seen["pairs"] == [("a", "2026-11-17")]

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no changed periods must not reach the database")

    monkeypatch.setattr(tasks, "get_session_factory", forbidden)
    assert (
        tasks.dispatch_order_review_recalc(["a"], reason="walmart_bill_sync", periods=()) is False
    )


def test_sync_enqueue_helpers_write_in_the_callers_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """评审 P1-1：同步处理器在写库的同一事务里入队——帮手只写、不提交、不踢任务；账单只入队
    变了且在重算范围内的期；没有键 / 没有期不碰数据库。"""
    session = FakeSession()
    seen: list[tuple[str, list[tuple[str, str]]]] = []

    def enqueue(_session: Any, *, source_account_ref: str, pairs: Any, reason: str) -> int:
        seen.append((reason, list(pairs)))
        return len(seen[-1][1])

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("must not touch the database or the broker")

    monkeypatch.setattr(tasks, "enqueue", enqueue)
    monkeypatch.setattr(tasks.order_review_recalc_task, "apply_async", forbidden)
    monkeypatch.setattr(
        tasks,
        "periods_for_recalc",
        lambda _s, **kw: [("a", "2026-11-03"), ("a", "2026-11-17")],
    )
    count = tasks.enqueue_changed_bill_periods(
        session,  # type: ignore[arg-type]
        store_id="a",
        period_keys={"2026-11-17", "2026-09-01"},
        reason="walmart_bill_sync",
    )
    assert (count, seen) == (1, [("walmart_bill_sync", [("a", "2026-11-17")])])

    monkeypatch.setattr(tasks, "affected_periods", lambda _s, **kw: [("b", "2026-11-03")])
    keys = AffectedKeys()
    keys.add("b", orders=["900001"])
    count = tasks.enqueue_changed_keys(
        session,  # type: ignore[arg-type]
        source_account_ref="primary",
        keys=keys,
        reason="wfs_cost_flow_sync",
    )
    assert (count, seen[-1]) == (1, ("wfs_cost_flow_sync", [("b", "2026-11-03")]))
    assert session.commits == 0

    monkeypatch.setattr(tasks, "periods_for_recalc", forbidden)
    monkeypatch.setattr(tasks, "affected_periods", forbidden)
    assert (
        tasks.enqueue_changed_bill_periods(
            session,  # type: ignore[arg-type]
            store_id="a",
            period_keys=(),
            reason="x",
        )
        == 0
    )
    assert (
        tasks.enqueue_changed_keys(
            session,  # type: ignore[arg-type]
            source_account_ref="primary",
            keys=AffectedKeys(),
            reason="x",
        )
        == 0
    )


def test_enqueue_affected_with_no_periods_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSession()

    def forbidden(**kwargs: Any) -> None:
        raise AssertionError("nothing to recalc, nothing to kick")

    monkeypatch.setattr(tasks.order_review_recalc_task, "apply_async", forbidden)
    outcome = tasks.enqueue_affected(session, [], reason="x")  # type: ignore[arg-type]
    assert outcome == (0, True)
    assert session.commits == 0


def test_kick_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**kwargs: Any) -> None:
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.order_review_recalc_task, "apply_async", boom)
    assert tasks.kick_order_review_recalc(reason="x") is False
    assert tasks.TASK_NAME == "settlement_profit.order_review_recalc"


def test_kick_failure_keeps_the_committed_queue_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSession()

    def boom(**kwargs: Any) -> None:
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks, "enqueue", lambda _s, **kw: len(list(kw["pairs"])))
    monkeypatch.setattr(tasks.order_review_recalc_task, "apply_async", boom)
    pairs = [("a", "2026-11-03"), ("b", "2026-11-03")]
    outcome = tasks.enqueue_affected(session, pairs, reason="x")  # type: ignore[arg-type]
    # 队列行已提交（sweep 会补上），调用方拿到"踢失败"去记运行事件
    assert outcome == (2, False)
    assert session.commits == 1


class Calculator:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        return None

    def recalc_period(self, store: str, period: str, **kwargs: Any) -> None:
        return None


def locked(acquired: bool) -> Any:
    @contextmanager
    def fake(_session: Any, *, wait: bool) -> Iterator[bool]:
        yield acquired

    return fake


@pytest.mark.parametrize(("pending", "kicks"), [(True, 1), (False, 0)])
def test_drain_continues_after_releasing_the_lock_when_work_is_left(
    monkeypatch: pytest.MonkeyPatch, pending: bool, kicks: int
) -> None:
    """重算修复 P0-04：算完 1 期、放锁之后还有可取的行，就 2 秒后续跑一次。"""
    calls: list[dict[str, Any]] = []
    order: list[str] = []

    @contextmanager
    def lock(_session: Any, *, wait: bool) -> Iterator[bool]:
        order.append(f"lock wait={wait}")
        yield True
        order.append("unlock")

    def drained(*args: Any, **kwargs: Any) -> DrainResult:
        order.append(f"drain max={kwargs['max_items']}")
        return DrainResult(calculated=1, hit_limit=True)

    def pending_now(*args: Any, **kwargs: Any) -> bool:
        order.append("pending?")
        return pending

    monkeypatch.setattr(tasks, "OrderReviewCalculator", Calculator)
    monkeypatch.setattr(tasks, "recalc_paused", lambda _s: False)
    monkeypatch.setattr(tasks, "drain_lock", lock)
    monkeypatch.setattr(tasks, "drain", drained)
    monkeypatch.setattr(tasks, "has_pending", pending_now)
    monkeypatch.setattr(
        tasks.order_review_recalc_task, "apply_async", lambda **kw: calls.append(kw)
    )
    tasks.drain_queue(FakeSession(), reason="x", wait_lock=True)  # type: ignore[arg-type]
    assert order == ["lock wait=True", "drain max=1", "unlock", "pending?"]
    assert [(call["kwargs"], call.get("countdown")) for call in calls] == [
        ({"reason": "drain_continue"}, 2)
    ] * kicks


@pytest.mark.parametrize(("paused", "acquired"), [(True, True), (False, False)])
def test_paused_or_locked_elsewhere_claims_nothing(
    monkeypatch: pytest.MonkeyPatch, paused: bool, acquired: bool
) -> None:
    """暂停时不拿锁、不领取；锁被别的扫描器拿着时直接退出（重算修复 P0-05 / P0-08）。"""

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("must not claim anything")

    monkeypatch.setattr(tasks, "OrderReviewCalculator", Calculator)
    monkeypatch.setattr(tasks, "recalc_paused", lambda _s: paused)
    monkeypatch.setattr(tasks, "drain_lock", locked(acquired) if not paused else forbidden)
    monkeypatch.setattr(tasks, "drain", forbidden)
    monkeypatch.setattr(tasks, "has_pending", lambda *a, **kw: False)
    result = tasks.drain_queue(FakeSession(), reason="x")  # type: ignore[arg-type]
    assert result == DrainResult()


@pytest.mark.parametrize(
    ("reason", "pending", "kicks"),
    [("walmart_bill_sync", True, 1), ("walmart_bill_sync", False, 0), ("drain_retry", True, 0)],
)
def test_lock_held_elsewhere_retries_once_after_30_seconds(
    monkeypatch: pytest.MonkeyPatch, reason: str, pending: bool, kicks: int
) -> None:
    """评审 P3-1：拿不到锁（多半是页面手动重算在算）且还有可取的行 → 30 秒后再试一次；
    再试本身拿不到锁就不再踢，交给 sweep。"""
    calls: list[dict[str, Any]] = []

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("must not claim anything")

    monkeypatch.setattr(tasks, "OrderReviewCalculator", Calculator)
    monkeypatch.setattr(tasks, "recalc_paused", lambda _s: False)
    monkeypatch.setattr(tasks, "drain_lock", locked(False))
    monkeypatch.setattr(tasks, "drain", forbidden)
    monkeypatch.setattr(tasks, "has_pending", lambda *a, **kw: pending)
    monkeypatch.setattr(
        tasks.order_review_recalc_task, "apply_async", lambda **kw: calls.append(kw)
    )
    result = tasks.drain_queue(FakeSession(), reason=reason)  # type: ignore[arg-type]
    assert result == DrainResult()
    assert [(call["kwargs"], call.get("countdown")) for call in calls] == [
        ({"reason": "drain_retry"}, 30)
    ] * kicks


@pytest.mark.parametrize(
    ("reason", "wait"),
    [("drain_continue", True), ("resume", True), ("walmart_bill_sync", False), ("sweep", False)],
)
def test_only_continue_and_resume_wait_for_the_lock(
    monkeypatch: pytest.MonkeyPatch, reason: str, wait: bool
) -> None:
    """评审 P3-2：只有续跑和恢复原地等锁；同步后的触发拿不到锁立即退出，不占 worker 槽。"""
    seen: list[bool] = []
    monkeypatch.setattr(tasks, "get_session_factory", lambda: lambda: FakeSession())
    monkeypatch.setattr(
        tasks, "drain_queue", lambda _s, *, reason, wait_lock: seen.append(wait_lock)
    )
    tasks.order_review_recalc_task.run(reason=reason)
    assert seen == [wait]


@pytest.mark.parametrize("pending", [True, False])
def test_sweep_only_drains_when_something_is_pending(
    monkeypatch: pytest.MonkeyPatch, pending: bool
) -> None:
    drained: list[str] = []
    monkeypatch.setattr(tasks, "get_session_factory", lambda: lambda: FakeSession())
    monkeypatch.setattr(tasks, "recalc_paused", lambda _s: False)
    monkeypatch.setattr(tasks, "has_pending", lambda *a, **kw: pending)
    monkeypatch.setattr(tasks, "drain_queue", lambda _s, *, reason: drained.append(reason))
    tasks.order_review_recalc_sweep.run()
    assert drained == (["sweep"] if pending else [])
    assert tasks.SWEEP_TASK_NAME == "settlement_profit.order_review_recalc_sweep"
