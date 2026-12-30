"""确认创建（C2b，Rocky 2026-11-04 / 2026-12-08）：运营按权限点「确认创建」就直接发 Walmart。

* 没有单独的「待批准」：点确认的人就是批准人。批准记录写进快照 ``snapshot.confirmation``
  （``approval_ref = confirm:<幂等键>``、谁、什么时候），worker 只认有这条记录的操作。
* 确认时在一个事务里：锁住（和国内仓同一把锁）→ 复核版本 / 分票 → 占住箱子 → 记操作和事件；
  提交后立即在任务中心建一次运行去发 Walmart。分票预览的哈希变了就拒绝，箱子已被占也拒绝。
* 快照 ``snapshot.order`` 带 pk / sku / item_id / gtin / msku / store_name / product_name /
  is_test / box_set.completed_at 等（#407 审核 P3：货件行的搜索、日期、测试单筛选都读它）。
* 同一个幂等键再点一次返回已有的操作；内容不同则 409。
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError

from app.core.api import ApiError
from app.modules.pmc_domestic.packing_rules import fingerprint
from app.modules.pmc_domestic.packing_service import (
    PackingService,
    conflict,
    missing,
    require_writable_database,
)
from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_wfs.allocation import allocate
from app.modules.pmc_wfs.creation_config import POLL_MAX_ATTEMPTS
from app.modules.pmc_wfs.creation_models import (
    WfsBoxHold,
    WfsCreation,
    WfsCreationEvent,
    WfsCreationTicket,
)
from app.modules.pmc_wfs.creation_schemas import (
    CreationDefaultsRead,
    OperationList,
    OperationRead,
    ShipmentRead,
    TicketRead,
)
from app.modules.pmc_wfs.creation_task import require_task_ready
from app.modules.pmc_wfs.holds import domestic_packing_lock_key
from app.modules.pmc_wfs.store_defaults import resolve_defaults

BUSINESS_TZ = ZoneInfo("Asia/Shanghai")


def confirmation(op) -> dict | None:
    """The 「确认创建」 record of an operation, or None (then nothing may reach Walmart)."""
    value = (op.snapshot or {}).get("confirmation") or {}
    if value.get("approval_ref") and value.get("by") and value.get("at"):
        return value
    return None


def default_delivery_at(defaults) -> datetime:
    """预计到仓 = 今天（北京）+ 发货日往后天数，北京时间零点。"""
    day = datetime.now(BUSINESS_TZ).date() + timedelta(days=int(defaults["ship_date_offset"]))
    return datetime(day.year, day.month, day.day, tzinfo=BUSINESS_TZ)


def _occupied(session, order_ids) -> set[tuple[UUID, int]]:
    return {
        (h.box_line_id, h.box_ordinal)
        for h in session.scalars(select(WfsBoxHold).where(WfsBoxHold.order_id.in_(order_ids)))
    }


def binding(op, t):
    return fingerprint(
        [
            str(op.id),
            str(t.id),
            op.request_hash,
            op.snapshot,
            op.store_id,
            op.source_account_ref,
            t.number,
            t.allocation,
            t.inbound_order_id,
        ]
    )


def bound(op, t):
    return (
        op.snapshot.get("execution_version") == 3
        and bool(op.snapshot.get("gateway_store"))
        and t.operation_id == op.id
        and op.snapshot.get("source_account_ref") == op.source_account_ref
        and (op.snapshot.get("order") or {}).get("store_id") == op.store_id
        and (confirmation(op) or {}).get("approval_ref") == f"confirm:{op.idempotency_key}"
        and t.result.get("binding") == binding(op, t)
    )


def delivery_state(t):
    result = t.result or {}
    state = result.get("delivery_state")
    if t.state == "SUCCEEDED" and result.get("shipments") and state in (None, "ACCEPTED"):
        return "ACCEPTED"
    if t.state == "FAILED" and not result.get("shipments") and not result.get("polling"):
        if state == "REJECTED":
            return state
        if (
            state == "NOT_SENT_PROVEN"
            and result.get("attempt")
            and result.get("unsent_attempt") == result["attempt"]
            and result.get("submissions") == 0
            and not result.get("submitted_at")
            and not result.get("labels")
            and result.get("binding")
        ):
            return state
    return "UNRESOLVED"


def eligible(op, tickets, gateway):
    if (
        len(tickets) != op.snapshot.get("shipment_count")
        or {t.number for t in tickets} != set(range(1, len(tickets) + 1))
        or any(not bound(op, t) or delivery_state(t) == "UNRESOLVED" for t in tickets)
    ):
        return set()
    # Any contradictory evidence invalidates the whole batch, including
    # otherwise eligible siblings. Do not silently discard the conflicting row.
    try:
        candidates = set()
        for ticket in tickets:
            if not ticket.inbound_order_id or not ticket.result.get("delivery_state"):
                return set()
            if delivery_state(ticket) == "NOT_SENT_PROVEN":
                if not gateway.unused(ticket.inbound_order_id):
                    return set()
                candidates.add(ticket.id)
        return candidates
    except Exception:
        return set()


class CreationService:
    """``reader`` = ``PendingReader`` (accounts, stores, order / detail in scope)."""

    def __init__(self, reader, gateway, dispatch, task_check=require_task_ready):
        self.reader, self.s, self.gateway, self.dispatch = reader, reader.session, gateway, dispatch
        # The task-center task must be able to carry the work before any box is held.
        self.task_check = task_check
        self.can_retry = False

    # ----- read -------------------------------------------------------------------------

    def preview(self, command, lock=False):
        selections = [command, *command.additional_selections]
        sources, identities, order_ids = [], {}, []
        for choice in sorted(selections, key=lambda s: str(s.order_id)):
            order = self.reader.order(choice.order_id, lock=lock)
            row = self.reader.detail(order.id)
            box = row.order.box_set
            if order.version != choice.expected_version:
                conflict("ORDER_VERSION_CHANGED")
            if not box or box.version != choice.expected_box_version:
                conflict("BOX_VERSION_CHANGED")
            if row.blocked_reasons:
                conflict("PACKING_NOT_ELIGIBLE")
            identity = (row.order.item_id, row.order.gtin, row.order.msku)
            if order.sku in identities and identities[order.sku] != identity:
                conflict("SKU_IDENTITY_CONFLICT")
            identities[order.sku] = identity
            sources.append((order, box))
            order_ids.append(order.id)
        if len({(o.source_account_ref, o.store_id, o.business_test) for o, _ in sources}) != 1:
            conflict("STORE_OR_TEST_MIXED")
        try:
            return allocate(command, sources, _occupied(self.s, order_ids))
        except ApiError as error:
            if (error.details or {}).get("reason") == "WFS_INSUFFICIENT_BOXES":
                raise ApiError(
                    code="WFS_NO_ELIGIBLE_BOXES",
                    status_code=409,
                    details={"reason": "WFS_NO_ELIGIBLE_BOXES"},
                ) from None
            raise

    def operation(self, ident, lock=False):
        stmt = select(WfsCreation).where(
            WfsCreation.id == ident,
            WfsCreation.source_account_ref.in_(self.reader.accounts),
        )
        if self.reader.stores is not None:
            stmt = stmt.where(WfsCreation.store_id.in_(self.reader.stores))
        op = self.s.scalar(stmt.with_for_update() if lock else stmt)
        if op is None:
            missing()
        return op

    def read(self, ident, names=None):
        op = self.operation(ident)
        tickets = self.s.scalars(
            select(WfsCreationTicket)
            .where(WfsCreationTicket.operation_id == op.id)
            .order_by(WfsCreationTicket.number)
        )
        tickets = list(tickets)
        allowed = set()
        if self.can_retry and any(delivery_state(t) == "NOT_SENT_PROVEN" for t in tickets):
            try:
                self.gateway.validate(op.snapshot)
                self.task_check(self.s, op.source_account_ref)
                allowed = eligible(op, tickets, self.gateway)
            except ApiError:
                pass
        if names is None:
            names = user_names(self.s, [op.actor_uid])
        return OperationRead(
            id=op.id,
            order_id=op.order_id,
            state=op.state,
            created_at=op.created_at,
            created_by=op.actor_uid,
            created_by_name=names.get(op.actor_uid, op.actor_uid),
            tickets=[self._ticket(t, t.id in allowed) for t in tickets],
        )

    @staticmethod
    def _ticket(t, allowed=False) -> TicketRead:
        result = t.result or {}
        polling = result.get("polling") or {}
        shipments = result.get("shipments") or {}
        return TicketRead(
            id=t.id,
            delivery_state=delivery_state(t),
            retry_allowed=allowed,
            retry_block_code=None
            if allowed
            else (
                "WFS_RESULT_UNKNOWN" if delivery_state(t) == "UNRESOLVED" else "WFS_RETRY_UNSAFE"
            ),
            number=t.number,
            inbound_order_id=t.inbound_order_id,
            state=t.state,
            allocation=t.allocation,
            shipments=[
                ShipmentRead(
                    shipment_id=sid,
                    label_state=value.get("state", "PENDING"),
                    platform_status=(shipments.get(sid) or {}).get("status"),
                    fc=(shipments.get(sid) or {}).get("fc"),
                    prints=int(value.get("prints", 0)),
                )
                for sid, value in (result.get("labels") or {}).items()
            ],
            error_code=t.error_code,
            error_message="请核对货件处理结果" if t.error_code else None,
            submissions=int(result.get("submissions", 0)),
            polls=polling.get("count") if polling else None,
            max_polls=polling.get("max", POLL_MAX_ATTEMPTS) if polling else None,
            next_poll_at=polling.get("next_at") if polling else None,
        )

    def list(self, order_id, page, size):
        self.reader.order(order_id)
        stmt = select(WfsCreation).where(
            or_(
                WfsCreation.order_id == order_id,
                WfsCreation.id.in_(
                    select(WfsCreationTicket.operation_id)
                    .join(WfsBoxHold, WfsBoxHold.ticket_id == WfsCreationTicket.id)
                    .where(WfsBoxHold.order_id == order_id)
                ),
            ),
            WfsCreation.source_account_ref.in_(self.reader.accounts),
        )
        if self.reader.stores is not None:
            stmt = stmt.where(WfsCreation.store_id.in_(self.reader.stores))
        total = self.s.scalar(select(func.count()).select_from(stmt.subquery()))
        ops = list(
            self.s.scalars(
                stmt.order_by(WfsCreation.created_at.desc(), WfsCreation.id)
                .offset((page - 1) * size)
                .limit(size)
            )
        )
        names = user_names(self.s, [op.actor_uid for op in ops])
        return OperationList(items=[self.read(op.id, names) for op in ops], total=total)

    def defaults(self, account, store_id=None):
        if account not in self.reader.accounts:
            raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
        if store_id and self.reader.stores is not None and store_id not in self.reader.stores:
            raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
        values = resolve_defaults(self.s, account, store_id)
        return CreationDefaultsRead(
            source_account_ref=account,
            store_id=store_id,
            expected_delivery_date=default_delivery_at(values).date().isoformat(),
            **values,
        )

    # ----- write ------------------------------------------------------------------------

    def confirm(self, cmd, actor):
        """「确认创建」：占箱、记操作，然后立即在任务中心建一次运行发 Walmart。"""
        require_writable_database(self.s)
        if cmd.source_account_ref not in self.reader.accounts:
            raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
        request = {"actor_uid": actor, **cmd.model_dump(mode="json")}
        # Preserve old request hashes for retries made before split selection existed.
        if cmd.selected_boxes is None:
            request.pop("selected_boxes", None)
            for choice in request["additional_selections"]:
                choice.pop("selected_boxes", None)
        digest = fingerprint(request)
        try:
            self.s.execute(text("SET LOCAL lock_timeout='5s'"))
            base = PackingService(self.s)
            base.lock(f"wfs-create:{cmd.source_account_ref}:{cmd.idempotency_key}")
            base.lock(domestic_packing_lock_key(cmd.source_account_ref))
            prior = self.s.scalar(
                select(WfsCreation).where(
                    WfsCreation.source_account_ref == cmd.source_account_ref,
                    WfsCreation.idempotency_key == cmd.idempotency_key,
                )
            )
            if prior:
                self.operation(prior.id)
                if prior.request_hash != digest:
                    conflict("IDEMPOTENCY_KEY_REUSED")
                result = self.read(prior.id)
                self.s.commit()
                return result
            preview = self.preview(cmd, lock=True)
            order = self.reader.order(cmd.order_id)
            if order.source_account_ref != cmd.source_account_ref:
                missing()
            if cmd.address_id is not None:
                from app.modules.pmc_wfs.shipping_addresses import verify_selection

                verify_selection(self.reader, order.store_id, cmd)
            if preview.preview_hash != cmd.preview_hash:
                conflict("ALLOCATION_PREVIEW_CHANGED")
            now = datetime.now(UTC)
            snapshot = {
                **request,
                "order": self._order_snapshot(order.id),
                "orders": [self._order_snapshot(s.order_id) for s in preview.selections],
            }
            defaults = resolve_defaults(self.s, cmd.source_account_ref, order.store_id)
            snapshot["creation_defaults"] = defaults
            if not snapshot.get("expected_delivery_at"):
                snapshot["expected_delivery_at"] = default_delivery_at(defaults).isoformat()
            snapshot["execution_version"] = 3
            snapshot["case_count_version"] = 1
            self.gateway.validate(snapshot)  # check gateway before holding boxes
            snapshot["gateway_store"] = self.gateway.store_code(snapshot)
            self.task_check(self.s, cmd.source_account_ref)
            snapshot["confirmation"] = {
                "approval_ref": f"confirm:{cmd.idempotency_key}",
                "by": actor,
                "at": now.isoformat(),
            }
            op = WfsCreation(
                id=uuid4(),
                order_id=order.id,
                source_account_ref=order.source_account_ref,
                store_id=order.store_id,
                idempotency_key=cmd.idempotency_key,
                request_hash=digest,
                snapshot=snapshot,
                actor_uid=actor,
                state="QUEUED",
                created_at=now,
            )
            self.s.add(op)
            self.s.flush()
            for allocation in preview.tickets:
                ticket = WfsCreationTicket(
                    id=uuid4(),
                    operation_id=op.id,
                    number=allocation.number,
                    state="QUEUED",
                    allocation=allocation.model_dump(mode="json"),
                    result={},
                )
                ticket.result = {"binding": binding(op, ticket), "dispatch": "initial"}
                self.s.add(ticket)
                self.s.flush()
                self.s.add_all(
                    [
                        WfsBoxHold(
                            ticket_id=ticket.id,
                            order_id=r.order_id,
                            box_line_id=r.line_id,
                            box_version=r.box_version,
                            box_ordinal=i,
                        )
                        for r in allocation.ranges
                        for i in range(r.start, r.end + 1)
                    ]
                )
            self.s.add(
                WfsCreationEvent(
                    operation_id=op.id,
                    actor_uid=actor,
                    kind="confirmed",
                    evidence={"request_hash": digest, "preview_hash": preview.preview_hash},
                )
            )
            self.s.flush()
            self.s.commit()
            ident = op.id
        except IntegrityError:
            self.s.rollback()
            conflict("WFS_BOXES_OCCUPIED_OR_INVALID")
        except Exception:
            self.s.rollback()
            raise
        self._dispatch(ident, "execute", actor)
        self.s.expire_all()
        return self.read(ident)

    def _order_snapshot(self, order_id) -> dict:
        """Frozen order identity for later read-backs and the list (#407 review P3)."""
        row = self.reader.detail(order_id)
        data = row.order.model_dump(mode="json")
        data["is_test"] = row.business_test
        return data

    def _dispatch(self, ident, action, actor):
        try:
            self.dispatch(str(ident), action)
        except Exception:
            self.s.rollback()
            self.s.add(
                WfsCreationEvent(
                    operation_id=ident,
                    actor_uid=actor,
                    kind="dispatch_failed",
                    evidence={"action": action},
                )
            )
            self.s.commit()

    def recover(self, ident, actor, action):
        """retry = 只重试已证实未发的票；reconcile = 立即回查；
        labels = 补取箱唛。"""
        require_writable_database(self.s)
        if action == "retry":
            return self.retry(ident, actor)
        op = self.operation(ident)
        if confirmation(op) is None:
            conflict("WFS_CONFIRMATION_REQUIRED")
        self.gateway.check(op.snapshot, action)
        if action == "labels" and (
            op.snapshot.get("execution_version") != 3
            or not any(
                t.state == "SUCCEEDED"
                and bound(op, t)
                and delivery_state(t) == "ACCEPTED"
                and not t.result.get("cancelled_at")
                and not t.result.get("cancel_pending")
                and any(
                    v.get("state") in ("PENDING", "FAILED")
                    for v in t.result.get("labels", {}).values()
                )
                for t in self.s.scalars(
                    select(WfsCreationTicket).where(WfsCreationTicket.operation_id == op.id)
                )
            )
        ):
            raise ApiError(
                code="WFS_REVIEW_REQUIRED",
                status_code=409,
                details={"reason": "WFS_REVIEW_REQUIRED"},
            ) from None
        self.s.add(
            WfsCreationEvent(
                operation_id=op.id, actor_uid=actor, kind=f"requested_{action}", evidence={}
            )
        )
        self.s.commit()
        try:
            self.dispatch(str(ident), action)
        except Exception:
            raise ApiError(code="WFS_DISPATCH_FAILED", status_code=503) from None
        self.s.expire_all()
        return self.read(ident)

    def retry(self, ident, actor):
        """只重试已证实未发的票。先把这票的箱子重新占上；这批还有提交中 / 待核实的票时拒绝。"""
        try:
            self.s.execute(text("SET LOCAL lock_timeout='5s'"))
            op = self.operation(ident, lock=True)
            if confirmation(op) is None:
                conflict("WFS_CONFIRMATION_REQUIRED")
            PackingService(self.s).lock(domestic_packing_lock_key(op.source_account_ref))
            tickets = list(
                self.s.scalars(
                    select(WfsCreationTicket)
                    .where(WfsCreationTicket.operation_id == op.id)
                    .order_by(WfsCreationTicket.number)
                    .with_for_update()
                )
            )
            ids = eligible(op, tickets, self.gateway)
            failed = [t for t in tickets if t.id in ids]
            if not failed:
                raise ApiError(
                    code="WFS_RETRY_UNSAFE", status_code=409, details={"reason": "WFS_RETRY_UNSAFE"}
                ) from None
            self.gateway.validate(op.snapshot)
            self.task_check(self.s, op.source_account_ref)
            for ticket in failed:
                self._hold_again(ticket, op)
                ticket.result = {"binding": binding(op, ticket), "dispatch": "retry"}
                ticket.state, ticket.error_code = "QUEUED", None
            op.state = "QUEUED"
            self.s.add(
                WfsCreationEvent(
                    operation_id=op.id,
                    actor_uid=actor,
                    kind="requested_retry",
                    evidence={"tickets": [str(t.id) for t in failed]},
                )
            )
            self.s.flush()
            self.s.commit()
        except IntegrityError:
            self.s.rollback()
            raise ApiError(
                code="WFS_BOXES_OCCUPIED_OR_INVALID",
                status_code=409,
                message="这票的箱子已被其他货件占用，不能重试",
                details={"reason": "WFS_BOXES_OCCUPIED_OR_INVALID"},
            ) from None
        except Exception:
            self.s.rollback()
            raise
        self._dispatch(ident, "retry", actor)
        self.s.expire_all()
        return self.read(ident)

    def _hold_again(self, ticket, op):
        ranges = ticket.allocation["ranges"]
        for order_id in {r["order_id"] for r in ranges}:
            row = self.reader.detail(UUID(str(order_id)), lock=True)
            box = row.order.box_set
            frozen = next((v for v in op.snapshot["orders"] if str(v["id"]) == str(order_id)), None)
            if (
                not frozen
                or row.order.store_id != op.store_id
                or row.order.source_account_ref != op.source_account_ref
                or row.order.version != frozen["version"]
            ):
                conflict("ORDER_VERSION_CHANGED")
            if not box or any(
                r["box_version"] != box.version for r in ranges if r["order_id"] == order_id
            ):
                conflict("BOX_VERSION_CHANGED")
        held = self.s.scalar(
            select(func.count()).select_from(WfsBoxHold).where(WfsBoxHold.ticket_id == ticket.id)
        )
        if held:
            raise ApiError(
                code="WFS_RETRY_UNSAFE", status_code=409, details={"reason": "WFS_RETRY_UNSAFE"}
            ) from None
        self.s.add_all(
            [
                WfsBoxHold(
                    ticket_id=ticket.id,
                    order_id=UUID(str(r["order_id"])),
                    box_line_id=UUID(str(r["line_id"])),
                    box_version=r["box_version"],
                    box_ordinal=i,
                )
                for r in ranges
                for i in range(r["start"], r["end"] + 1)
            ]
        )
        self.s.flush()

    # ----- labels -----------------------------------------------------------------------

    def batch_labels(self, items, actor=None):
        """Lock in stable order, emit in selection order and commit print events together."""
        from io import BytesIO

        from pypdf import PdfReader, PdfWriter

        try:
            documents = {}
            size = 0
            for item in sorted(items, key=lambda i: i.operation_id):
                pdf = self.label(item.operation_id, item.shipment_id, actor, commit=False)
                size += len(pdf)
                if size > 64 * 1024 * 1024:
                    raise ApiError(code="WFS_LABEL_BATCH_TOO_LARGE", status_code=422)
                documents[item.operation_id, item.shipment_id] = pdf
            writer = PdfWriter()
            output = BytesIO()
            try:
                for item in items:
                    reader = PdfReader(
                        BytesIO(documents[item.operation_id, item.shipment_id]), strict=True
                    )
                    if not reader.pages:
                        raise ValueError("empty label")
                    for page in reader.pages:
                        writer.add_page(page)
                writer.write(output)
            except Exception as exc:
                raise ApiError(code="WFS_LABEL_INVALID", status_code=409) from exc
            if actor is not None:
                self.s.commit()
            return output.getvalue()
        except Exception:
            self.s.rollback()
            raise

    def label(self, ident, shipment_id, actor=None, *, commit=True):
        """箱唛 PDF。``actor`` 给了就记一次打印（次数 + 谁 / 什么时候 + 事件）。不调 Walmart。"""
        import base64

        op = self.operation(ident)
        stmt = select(WfsCreationTicket).where(WfsCreationTicket.operation_id == op.id)
        if actor is not None:
            require_writable_database(self.s)
            stmt = stmt.with_for_update()
        for ticket in self.s.scalars(stmt.order_by(WfsCreationTicket.number)):
            labels = dict((ticket.result or {}).get("labels") or {})
            from app.modules.pmc_wfs.shipment_status import cancelled

            if ticket.result.get("cancel_pending") and shipment_id in labels:
                conflict("WFS_CANCEL_PENDING")
            if cancelled((ticket.result.get("shipments", {}).get(shipment_id) or {}).get("status")):
                conflict("WFS_SHIPMENT_CANCELLED")
            entry = labels.get(shipment_id)
            if not entry or entry.get("state") != "READY":
                continue
            import hashlib

            pdf = base64.b64decode(entry["pdf"], validate=True)
            if entry.get("sha256") and entry["sha256"] != hashlib.sha256(pdf).hexdigest():
                raise ApiError(code="WFS_LABEL_INVALID", status_code=409)
            if actor is not None:
                labels[shipment_id] = {
                    **entry,
                    "prints": int(entry.get("prints", 0)) + 1,
                    "printed_at": datetime.now(UTC).isoformat(),
                    "printed_by": actor,
                }
                ticket.result = {**ticket.result, "labels": labels}
                self.s.add(
                    WfsCreationEvent(
                        operation_id=op.id,
                        actor_uid=actor,
                        kind="label_printed",
                        evidence={
                            "shipment_id": shipment_id,
                            "prints": labels[shipment_id]["prints"],
                        },
                    )
                )
                if commit:
                    self.s.commit()
                else:
                    self.s.flush()
            return pdf
        self.s.rollback()
        missing()
