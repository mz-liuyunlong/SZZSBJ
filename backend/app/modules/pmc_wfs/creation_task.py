"""「WFS 创建结果拉取」：数据中心 · 任务中心里的一个任务（Rocky 2026-11-04）。

PMC 的同步和定时任务统一走任务中心，频率、开关、日志、重试都在那里看，WFS 不另起定时器或
worker 入口。

* 任务中心按 cron（默认每 3 分钟）建一次运行；每次运行处理该账号下所有要处理的票：
  已批准待执行 → 提交 Walmart；提交中且到了查询时间 → 用我方单号查一次（单票最多 10 次，
  10 次仍查不到判失败并释放箱子，见 ``creation_worker``）；结果待核实 → 查一次；
  页面上点了「立即查询」/「补取箱唛」的票 → 处理一次。
* 批准、重试、立即查询、补取箱唛不等下一个 3 分钟：在任务中心里立即建一次手动运行
  （等同「立即同步」）。任务没注册或被关掉时只记一条事件，等下一次定时运行。
* 一次运行里每个操作一条明细（work item），失败原因写在明细上；任何一个操作出错，这次运行
  记失败，可在任务中心点重试。
* 是否真的调用 Walmart 仍由 ``WFS_CREATION_MODE`` 决定；关闭时有待处理的票，运行记失败并
  写明原因，没有待处理的票就是一次空的成功运行。
* 运行的租约、心跳、超时和收尾由任务中心统一负责（``integration_sync.execution`` 的
  ``wfs_creation`` 分支，#400 / #409 之后的写法）；本处理器只处理业务、每个操作后续一次租约。
* 注册：``scripts/bootstrap_wfs_creation_task.py <来源账号>``（幂等；定时默认关，上线时在
  任务中心打开）。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select

from app.core.api import ApiError
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    IntegrationSyncRunWorkItem,
)
from app.modules.pmc_wfs.creation_models import WfsCreation, WfsCreationTicket

logger = logging.getLogger("app.pmc_wfs.creation_task")

PROVIDER = "walmart"
INTERFACE_KEY = "wfsCreationResultPoll"
DISPLAY_NAME = "WFS 创建结果拉取"
HANDLER_KEY = "walmart.pmc_wfs.creation_result_poll.v1"
ENDPOINT = "pmc-wfs://creation-result-poll"
CONTRACT_VERSION = "pmc-wfs-creation-result-poll-v1"
DEFAULT_CRON = "*/3 * * * *"
ACTOR = "wfs-creation-task"
REQUESTED = "requested"  # ticket.result key: reconcile / labels asked for on the page
STUCK_AFTER = timedelta(minutes=10)
OPEN_STATES = ("QUEUED", "RUNNING", "UNKNOWN")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def due_actions(tickets, now: datetime) -> list[str]:
    """What one task run does for one confirmed operation, in order."""
    from app.modules.pmc_wfs.creation_worker import fc_check_due, poll_due

    actions: list[str] = []
    states = {t.state for t in tickets}
    requested = {t.result.get(REQUESTED) for t in tickets} - {None}
    if "QUEUED" in states:
        actions.append("execute")  # also a retry: the worker reads back before resending
    stuck = any(
        t.state == "RUNNING"
        and not t.result.get("polling")
        and t.result.get("started_at")
        and now - datetime.fromisoformat(t.result["started_at"]) >= STUCK_AFTER
        for t in tickets
    )
    if "reconcile" in requested or "UNKNOWN" in states or stuck:
        actions.append("reconcile")
    if any(
        t.state == "RUNNING" and t.result.get("polling") and poll_due(t.result["polling"], now)
        for t in tickets
    ):
        actions.append("poll")
    fc_due = any(t.state == "SUCCEEDED" and fc_check_due(t.result, now) for t in tickets)
    if "labels" in requested or fc_due:
        actions.append("labels")  # labels mode also reads the missing FC back
    return actions


def pending_operations(session, account: str, now: datetime) -> list[tuple[UUID, list[str], int]]:
    """Confirmed operations of ``account`` with something due: (id, actions, ticket count)."""
    rows = session.execute(
        select(WfsCreation.id, WfsCreationTicket)
        .join(WfsCreationTicket, WfsCreationTicket.operation_id == WfsCreation.id)
        .where(
            WfsCreation.source_account_ref == account,
            WfsCreation.snapshot["confirmation"]["approval_ref"].as_string().is_not(None),
            or_(
                WfsCreationTicket.state.in_(OPEN_STATES),
                WfsCreationTicket.result[REQUESTED].as_string().is_not(None),
                WfsCreationTicket.result["fc_check"].is_not(None),
            ),
        )
        .order_by(WfsCreation.created_at, WfsCreationTicket.number)
    ).all()
    grouped: dict[UUID, list] = defaultdict(list)
    for ident, ticket in rows:
        grouped[ident].append(ticket)
    result = []
    for ident, tickets in grouped.items():
        actions = due_actions(tickets, now)
        if actions:
            result.append((ident, actions, len(tickets)))
    return result


def _clear_requests(factory, ident: UUID) -> None:
    with factory() as session:
        tickets = session.scalars(
            select(WfsCreationTicket)
            .where(WfsCreationTicket.operation_id == ident)
            .with_for_update()
        )
        for ticket in tickets:
            if REQUESTED in ticket.result:
                ticket.result = {k: v for k, v in ticket.result.items() if k != REQUESTED}
        session.commit()


def _ticket_states(factory, ident: UUID) -> dict[UUID, str]:
    with factory() as session:
        return dict(
            session.execute(
                select(WfsCreationTicket.id, WfsCreationTicket.state).where(
                    WfsCreationTicket.operation_id == ident
                )
            ).all()
        )


class WfsCreationResultPollHandler:
    """Executes one task-center run of 「WFS 创建结果拉取」 for one account.

    ``integration_sync.execution`` has already checked the interface, trigger and config,
    taken the lease and marked the run running; this handler only does the work and finishes
    the run (succeeded / failed)."""

    handler_key = HANDLER_KEY

    def __init__(self, session, *, heartbeat=None, gateway=None, factory=None, now=None) -> None:
        self.session = session
        self._heartbeat = heartbeat
        self._gateway = gateway
        self._factory = factory
        self._now = now

    def _deps(self):
        if self._factory is None:
            from app.db.session import get_session_factory

            self._factory = get_session_factory()
        if self._gateway is None:
            from app.modules.pmc_wfs.gateway import get_creation_gateway

            self._gateway = get_creation_gateway()
        return self._factory, self._gateway

    def _beat(self) -> None:
        if self._heartbeat is not None:
            self._heartbeat()

    def execute(self, run: IntegrationSyncRun, interface: IntegrationInterface) -> None:
        if (
            run.provider != PROVIDER
            or run.interface_key != INTERFACE_KEY
            or interface.handler_key != HANDLER_KEY
        ):
            return self._fail(run, "SYNC_WFS_CREATION_NOT_AUTHORIZED")
        try:
            self._process(run)
        except Exception as error:  # the run must not stay "running"
            self.session.rollback()
            logger.exception("wfs_creation_poll_failed run_id=%s", run.id)
            self._fail(run, getattr(error, "code", None) or "SYNC_WFS_CREATION_FAILED")

    def _process(self, run: IntegrationSyncRun) -> None:
        from app.modules.pmc_wfs.creation_worker import run_operation

        factory, gateway = self._deps()
        now = self._now or _utc_now()
        with factory() as session:
            pending = pending_operations(session, run.source_account_ref, now)
        if pending and not gateway.enabled:
            # 开关关着 → WFS_CREATION_DISABLED；别的原因（如通道只读）沿用网关自己的错误码，
            # 与确认创建返回的一致（#420 审核 P1）
            code = getattr(gateway, "code", None)
            if code in (None, "WFS_EXECUTION_DISABLED"):
                code = "WFS_CREATION_DISABLED"
            # 停止建货件：还没发出的票（QUEUED）判失败、放回箱子，不让箱子一直被占着；
            # 已发出待核实的票不动，等线路恢复后再回查（#424 终审）
            for ident, actions, _count in pending:
                if "execute" in actions:
                    try:
                        run_operation(factory, gateway, ident, "execute")
                    except ApiError:
                        pass
            return self._fail(run, code, getattr(gateway, "reason", None) or "WFS 创建未启用")
        failed = 0
        for ordinal, (ident, actions, count) in enumerate(pending, start=1):
            work = IntegrationSyncRunWorkItem(
                id=uuid4(),
                run_id=run.id,
                ordinal=ordinal,
                request_kind="offset_page",
                scope_key=str(ident),
                status="running",
                attempt_count=1,
                offset_value=0,
                length_value=max(count, 1),
                request_safe_params={"operation_id": str(ident), "actions": actions},
                started_at=_utc_now(),
            )
            self.session.add(work)
            run.work_items_total += 1
            run.records_seen += count
            self.session.commit()
            self._beat()
            before = _ticket_states(factory, ident)
            try:
                for action in actions:
                    run_operation(factory, gateway, ident, action)
                _clear_requests(factory, ident)
                after = _ticket_states(factory, ident)
                changed = sum(1 for k, v in after.items() if before.get(k) != v)
                work.status, work.response_count = "succeeded", changed
                run.work_items_succeeded += 1
                run.records_written += changed
            except Exception as error:
                failed += 1
                code = getattr(error, "code", None) or type(error).__name__
                details = getattr(error, "details", None) or {}
                work.status, work.error_code = "failed", str(code)[:128]
                work.error_message = str(details.get("reason") or code)[:500]
                run.work_items_failed += 1
                logger.warning("wfs_creation_poll_item_failed op=%s code=%s", ident, code)
            work.finished_at = _utc_now()
            self.session.commit()
        if failed:
            return self._fail(
                run, "SYNC_WFS_CREATION_PARTIAL", f"{failed} 个创建操作处理失败，见明细"
            )
        run.status, run.finished_at = "succeeded", _utc_now()
        self.session.commit()

    def _fail(self, run, code: str, message: str | None = None) -> None:
        run.status = "failed"
        run.error_code = code[:128]
        run.error_message = (message or "")[:500] or None
        run.finished_at = _utc_now()
        if run.started_at is None:
            run.started_at = run.finished_at
        self.session.commit()


# ----- 注册与立即运行 ----------------------------------------------------------------------


def is_creation_interface(interface) -> bool:
    """The task-center interface row of this task (provider, key and handler all match)."""
    return (
        interface.provider == PROVIDER
        and interface.interface_key == INTERFACE_KEY
        and interface.handler_key == HANDLER_KEY
    )


def interface_and_config(session, account: str):
    interface = session.scalar(
        select(IntegrationInterface).where(
            IntegrationInterface.provider == PROVIDER,
            IntegrationInterface.interface_key == INTERFACE_KEY,
        )
    )
    if interface is None:
        return None, None
    config = session.scalar(
        select(IntegrationSyncConfig).where(
            IntegrationSyncConfig.interface_id == interface.id,
            IntegrationSyncConfig.source_account_ref == account,
        )
    )
    return interface, config


def task_not_ready(session, account: str) -> str | None:
    """Why 「确认创建」 must wait for this account, or None when the task can carry it.

    #413 终审 P1-2: confirmed work must never sit in the queue. A confirm queues an immediate
    run, but when one is already running that request is refused and only the 3-minute
    schedule picks the work up, so creation is allowed only while the task is registered,
    switched on *and* its schedule is on."""
    interface, config = interface_and_config(session, account)
    if interface is None or config is None:
        return "任务中心「WFS 创建结果拉取」还没登记"
    if not interface.outbound_enabled or not config.is_enabled:
        return "任务中心「WFS 创建结果拉取」已关闭"
    if not config.schedule_enabled:
        return "任务中心「WFS 创建结果拉取」每 3 分钟的定时没打开"
    # A schedule that is on but cannot be parsed never fires (#413 review P3-3).
    from app.modules.integration_sync.scheduler import next_cron_instant

    try:
        next_cron_instant(config.schedule_cron or "", _utc_now())
    except Exception:
        return "任务中心「WFS 创建结果拉取」的定时时间写得不对，不会触发"
    return None


def require_task_ready(session, account: str) -> None:
    reason = task_not_ready(session, account)
    if reason:
        raise ApiError(
            code="WFS_CREATION_TASK_NOT_READY",
            status_code=503,
            message=f"{reason}，请联系管理员；未创建货件，也未占用箱子",
            details={"reason": "WFS_CREATION_TASK_NOT_READY"},
        )


def bootstrap(session, account: str) -> tuple[str, str]:
    """Register the task for ``account`` (idempotent; existing rows are left as they are).
    The config is enabled (so 「确认创建」 can queue a run at once) but the 3-minute schedule
    stays off: an admin turns it on in 任务中心 at launch. Returns (interface, config) status."""
    account = account.strip()
    if not account or len(account) > 128:
        raise ValueError("WFS_CREATION_TASK_ACCOUNT_INVALID")
    interface, config = interface_and_config(session, account)
    interface_status = config_status = "existing"
    if interface is None:
        interface = IntegrationInterface(
            id=uuid4(),
            provider=PROVIDER,
            interface_key=INTERFACE_KEY,
            display_name=DISPLAY_NAME,
            method="POST",
            endpoint_path=ENDPOINT,
            request_kind="offset_page",
            handler_key=HANDLER_KEY,
            contract_version=CONTRACT_VERSION,
            outbound_enabled=True,
        )
        session.add(interface)
        session.flush()
        interface_status = "created"
    if config is None:
        session.add(
            IntegrationSyncConfig(
                id=uuid4(),
                interface_id=interface.id,
                source_account_ref=account,
                is_enabled=True,
                schedule_enabled=False,
                schedule_cron=DEFAULT_CRON,
                schedule_timezone="UTC",
                max_attempts=1,
            )
        )
        config_status = "created"
    session.commit()
    return interface_status, config_status


def request_run(session, account: str, actor: str, reason: str) -> tuple[UUID | None, str | None]:
    """Queue one immediate task-center run (like 「立即同步」).

    Returns (run id, None), or (None, why not) when no run was queued: the task is not
    registered (``WFS_CREATION_TASK_NOT_REGISTERED``), switched off
    (``SYNC_CONFIG_DISABLED`` / ``SYNC_INTERFACE_DISABLED``) or the task center refused it
    (its error code, e.g. one already running). The next scheduled run picks the work up."""
    from app.modules.integration_sync.schemas import TriggerRequest
    from app.modules.integration_sync.service import IntegrationSyncService
    from app.modules.integration_sync.tasks import TaskDispatchError, dispatch_sync_run

    interface, config = interface_and_config(session, account)
    if interface is None or config is None:
        return None, "WFS_CREATION_TASK_NOT_REGISTERED"
    if not config.is_enabled:
        return None, "SYNC_CONFIG_DISABLED"
    if not interface.outbound_enabled:
        return None, "SYNC_INTERFACE_DISABLED"
    try:
        created = IntegrationSyncService(session).create_manual_run(
            config.id,
            TriggerRequest(reason=reason[:500]),
            actor_ref=actor,
            request_id=f"wfs-creation:{uuid4()}",
            account_refs=frozenset({account}),
        )
    except ApiError as error:
        session.rollback()
        code = str(getattr(error, "code", None) or "SYNC_RUN_NOT_CREATED")[:128]
        logger.warning("wfs_creation_run_not_queued account=%s code=%s", account, code)
        return None, code
    try:
        dispatch_sync_run(created.run_id)
    except TaskDispatchError:
        logger.warning("wfs_creation_run_dispatch_deferred run_id=%s", created.run_id)
    return created.run_id, None


def dispatch_creation(operation_id, action="execute", factory=None):
    """CreationService dispatcher: mark what the page asked for, then run the task now."""
    from app.modules.pmc_wfs.creation_models import WfsCreationEvent

    if factory is None:
        from app.db.session import get_session_factory

        factory = get_session_factory()
    ident = UUID(str(operation_id))
    with factory() as session:
        op = session.get(WfsCreation, ident)
        if op is None:
            return None
        if action in ("reconcile", "labels"):
            tickets = session.scalars(
                select(WfsCreationTicket)
                .where(WfsCreationTicket.operation_id == ident)
                .with_for_update()
            )
            for ticket in tickets:
                wanted = (
                    ticket.state in OPEN_STATES
                    if action == "reconcile"
                    else ticket.state == "SUCCEEDED"
                )
                if wanted:
                    ticket.result = {**ticket.result, REQUESTED: action}
            session.commit()
        run_id, why = request_run(session, op.source_account_ref, ACTOR, f"WFS 创建 {action}")
        if run_id is None:
            logger.warning(
                "wfs_creation_waiting_task_center op=%s action=%s code=%s", ident, action, why
            )
            session.add(
                WfsCreationEvent(
                    operation_id=ident,
                    actor_uid=ACTOR,
                    kind="waiting_task_center",
                    evidence={"action": action, "code": why},
                )
            )
            session.commit()
        return run_id


def get_creation_dispatcher():
    return dispatch_creation
