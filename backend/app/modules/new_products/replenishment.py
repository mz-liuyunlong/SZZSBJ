"""Independent post-tracking procurement, using the existing 0088 foundation."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import func, or_, select, text, tuple_

from app.core.api import ApiError
from app.modules.new_products.historical_tracking import snapshots as historical_snapshots
from app.modules.new_products.models import (
    NewProductRegistry,
    NewProductReplenishmentApplication,
    PurchaseApplication,
)
from app.modules.new_products.schemas import TrackingWrite
from app.modules.new_products.service import NewProductService, serialized

SUCCESS = "打品成功"
R = NewProductReplenishmentApplication
N = NewProductRegistry


def fail(code, message, status=409):
    raise ApiError(code=code, message=message, status_code=status)


def version(row):
    # Immutable submission, exactly one terminal review. No edits/resubmits of a row.
    return 1 if row.status == "submitted" else 2


def scoped_statement(accounts):
    return select(R, N).join(N, R.registry_id == N.id).where(N.source_account_ref.in_(accounts))


def find(session, accounts, application_id, *, lock=False):
    stmt = scoped_statement(accounts).where(R.id == application_id)
    if lock:
        stmt = stmt.with_for_update(of=R).execution_options(populate_existing=True)
    result = session.execute(stmt).first()
    return tuple(result) if result is not None else None


def carrier(row, registry):
    """Read-only shape consumed by the existing purchase transport/audit code."""
    return SimpleNamespace(
        id=row.id,
        source_account_ref=registry.source_account_ref,
        store_id=registry.store_id,
        item_id=registry.item_id,
        status=row.status,
        version=version(row),
        score_snapshot=row.facts_snapshot_json,
        requested_qty=int(row.requested_qty),
    )


def exact_key(reg):
    return (reg.source_account_ref, reg.store_id, reg.item_id)


def repeat_matches(row, registry, key, actor, body):
    snapshot = row.facts_snapshot_json or {}
    return (
        exact_key(registry) == key
        and row.applicant_id == actor
        and int(row.requested_qty) == body.requested_qty
        and row.application_reason == body.reason.strip()
        and snapshot.get("request_tracking_reason") == body.tracking_reason
        and snapshot.get("request_tracking_version") == body.tracking_version
    )


def result(row):
    return {
        "application_id": str(row.id),
        "status": row.status,
        "version": version(row),
        "tracking_result": SUCCESS,
    }


def submit(session, source, accounts, body, actor):
    """Atomic optional success confirmation + request; never call Lingxing here."""
    key = (body.source_account_ref, body.store_id, body.item_id)
    if key[0] not in accounts:
        fail("NP_REPLENISHMENT_NOT_FOUND", "商品不存在或无权限访问", 404)
    service = NewProductService(session, read_session=source)
    try:
        # Same item lock as initial-purchase submission; serialize across both paths.
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": "PR337_PURCHASE_" + ":".join(key)},
        )
        previous = find(session, accounts, body.request_id, lock=True)
        if previous:
            row, registry = previous
            if not repeat_matches(row, registry, key, actor, body):
                fail("NP_REPLENISHMENT_IDEMPOTENCY_CONFLICT", "申请编号已使用，请重新打开页面")
            answer = result(row)
            session.commit()
            return answer
        if (
            session.scalar(
                select(PurchaseApplication.id).where(PurchaseApplication.id == body.request_id)
            )
            is not None
        ):
            fail("NP_REPLENISHMENT_IDEMPOTENCY_CONFLICT", "申请编号已使用，请重新打开页面")
        registry = session.scalar(
            select(N).where(tuple_(N.source_account_ref, N.store_id, N.item_id) == key)
        )
        if registry is None:
            fail("NP_REPLENISHMENT_REGISTRY_MISSING", "本地商品档案尚未同步，不能申请补货")
        if (
            service.write_repo.active_purchase(*key, lock=True)
            or session.scalar(
                select(R.id).where(R.registry_id == registry.id, R.status == "submitted").limit(1)
            )
            is not None
        ):
            fail("NP_REPLENISHMENT_PENDING", "已有待审批采购申请，请勿重复提交")
        history = historical_snapshots(session, accounts, [key])
        listing = service._listing(accounts, *key, **({"historical": history} if history else {}))
        if not listing.local_sku or not listing.gtin:
            fail("NP_REPLENISHMENT_IDENTITY_MISSING", "SKU 或 GTIN 未核实，不能提交补货", 422)
        if body.tracking_reason is not None:
            service.save_tracking(
                accounts,
                TrackingWrite(
                    source_account_ref=key[0],
                    store_id=key[1],
                    item_id=key[2],
                    decision=SUCCESS,
                    reason=body.tracking_reason,
                    expected_version=body.tracking_version,
                ),
                actor,
                commit=False,
            )
            session.flush()
        from .tracking_archive import EMPTY, lock, states

        lock(session, key)
        if states(session, [key]).get(key, EMPTY)["archived"]:
            fail("NP_TRACKING_ARCHIVED", "已归档商品不能新申请补货，请先恢复归档")
        final = service._final_decisions([key]).get(key)
        if final is None or final.result != SUCCESS:
            fail("NP_REPLENISHMENT_SUCCESS_REQUIRED", "仅已确认打品成功的商品可申请补货")
        saved = final.snapshot if isinstance(final.snapshot, dict) else {}
        # Preserve existing evidence; never synthesize a first-purchase score.
        snapshot = {
            "purchase_kind": "replenishment",
            "tracking_result": SUCCESS,
            "tracking_decided_at": final.decided_at,
            "listing": listing.model_dump(mode="json"),
            "evaluation": saved.get("evaluation"),
            "facts": saved.get("facts"),
            "request_tracking_reason": body.tracking_reason,
            "request_tracking_version": body.tracking_version,
        }
        row = R(
            id=body.request_id,
            registry_id=registry.id,
            requested_qty=body.requested_qty,
            status="submitted",
            applicant_id=actor,
            application_reason=body.reason.strip(),
            facts_snapshot_json=serialized(snapshot),
        )
        session.add(row)
        service._event(
            *key,
            "replenishment_submitted",
            actor,
            {
                "application_id": str(row.id),
                "requested_qty": body.requested_qty,
                "reason": body.reason.strip(),
            },
        )
        session.flush()
        answer = result(row)
        session.commit()
        return answer
    except Exception:
        session.rollback()
        raise


def list_page(session, query, accounts, actor, reviewer, admin=False, *, view_all=False):
    from app.modules.approvals.new_product_purchase_bridge import purchase_visibility
    from app.modules.approvals.schemas import ApprovalListData, ApprovalMeta

    stmt = scoped_statement(accounts).where(
        purchase_visibility(R, actor, reviewer, view_all=admin or view_all, tab=query.tab)
    )
    if query.risk_level:
        stmt = stmt.where(text("false"))
    if query.keyword.strip():
        needle = "%" + query.keyword.strip() + "%"
        stmt = stmt.where(
            or_(
                N.item_id.ilike(needle),
                N.store_id.ilike(needle),
                R.application_reason.ilike(needle),
                R.facts_snapshot_json["listing"]["local_sku"].as_string().ilike(needle),
                R.facts_snapshot_json["listing"]["local_name"].as_string().ilike(needle),
            )
        )
    count = session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = session.execute(
        stmt.order_by(R.created_at.desc(), R.id.desc())
        .offset((query.page - 1) * query.page_size)
        .limit(query.page_size)
    ).all()
    return ApprovalListData(
        items=[approval_item(row, reg, actor, reviewer, admin) for row, reg in rows]
    ), ApprovalMeta(total=count, page=query.page, page_size=query.page_size)


def approval_item(row, registry, actor, reviewer, admin=False):
    from app.modules.approvals.new_product_purchase_bridge import _numeric
    from app.modules.approvals.schemas import ApprovalItem

    snap = row.facts_snapshot_json or {}
    listing = snap.get("listing") or {}
    details = {
        "purchase_kind": "replenishment",
        "application_source": "operator",
        "product_name": listing.get("local_name") or listing.get("title") or registry.product_name,
        "sku": listing.get("local_sku") or registry.sku,
        "msku": listing.get("msku") or registry.msku,
        "item_id": registry.item_id,
        "store_id": registry.store_id,
        "store_name": listing.get("store_name") or registry.store_name,
        "owner_name": listing.get("owner_name") or registry.owner_name,
        "requested_qty": int(row.requested_qty),
        "suggested_qty": None,
        "approved_qty": int(row.approved_qty) if row.approved_qty is not None else None,
        "sales_30d": _numeric(listing.get("sales_30d")),
        "estimated_sellable_days": None,
        "analysis": {"stockAvailable": _numeric(listing.get("wfs_available_quantity"))},
        "tracking_result": snap.get("tracking_result"),
        "tracking_decided_at": snap.get("tracking_decided_at"),
    }
    return ApprovalItem(
        id=str(row.id),
        version=version(row),
        approval_type="new_product_purchase",
        business_ref=registry.item_id,
        title=details["product_name"] or registry.item_id,
        source_account_ref=registry.source_account_ref,
        applicant_id=row.applicant_id,
        status=row.status,
        risk_level="unknown",
        amount=None,
        currency_code=None,
        submitted_at=row.created_at,
        reviewed_at=row.reviewed_at,
        reviewed_by=row.reviewed_by,
        reason=row.application_reason,
        can_review=bool(
            reviewer and row.status == "submitted" and (admin or row.applicant_id != actor)
        ),
        purchase_details=details,
    )


def detail(session, accounts, application_id, actor, reviewer, admin=False, *, view_all=False):
    from app.modules.approvals.new_product_purchase_bridge import purchase_visibility
    from app.modules.approvals.schemas import ApprovalDetail, ApprovalEventRead

    stmt = scoped_statement(accounts).where(
        R.id == application_id, purchase_visibility(R, actor, reviewer, view_all=admin or view_all)
    )
    found = session.execute(stmt).first()
    if not found:
        return None
    row, registry = found
    item = approval_item(row, registry, actor, reviewer, admin)
    events = [
        ApprovalEventRead(
            event_type="replenishment_submitted",
            actor_id=row.applicant_id,
            note=row.application_reason,
            created_at=row.created_at,
        )
    ]
    if row.reviewed_by and row.reviewed_at:
        events.append(
            ApprovalEventRead(
                event_type="replenishment_" + row.status,
                actor_id=row.reviewed_by,
                note=row.review_reason,
                created_at=row.reviewed_at,
            )
        )
    return ApprovalDetail(
        **item.model_dump(),
        snapshot={
            "store_id": registry.store_id,
            "item_id": registry.item_id,
            "replenishment_snapshot": row.facts_snapshot_json,
            "requested_qty": int(row.requested_qty),
            "approved_qty": int(row.approved_qty) if row.approved_qty is not None else None,
            "review_reason": row.review_reason,
        },
        current_case=None,
        data_changed=False,
        events=events,
    )


def decide(session, accounts, application_id, body, actor, *, allow_self=False):
    from app.modules.new_products.purchase_plan_service import (
        create_and_record_local_plan,
        ensure_no_attempt,
    )

    try:
        found = find(session, accounts, application_id, lock=True)
        if not found:
            fail("NP_REPLENISHMENT_NOT_FOUND", "申请不存在", 404)
        row, registry = found
        if row.status != "submitted" or body.expected_version != version(row):
            fail("NP_REPLENISHMENT_CONFLICT", "申请已处理，请刷新")
        if row.applicant_id == actor and not allow_self:
            fail("NP_REPLENISHMENT_SELF_REVIEW", "不能审批自己的申请", 403)
        if body.decision not in ("approved", "rejected"):
            fail("NP_REPLENISHMENT_DECISION_INVALID", "不支持的审批操作", 422)
        if body.decision == "rejected" and len(body.note.strip()) < 5:
            fail("NP_REPLENISHMENT_REJECTION_REASON", "驳回原因至少5字", 422)
        if (row.facts_snapshot_json or {}).get("tracking_result") != SUCCESS:
            fail("NP_REPLENISHMENT_SUCCESS_REQUIRED", "打品成功证据缺失")
        app = carrier(row, registry)
        ensure_no_attempt(session, app)
        receipt = None
        approved_qty = None
        if body.decision == "approved":
            if not body.purchase_store_id or body.approved_qty is None:
                fail("NP_REPLENISHMENT_APPROVAL_FIELDS", "请选择采购店铺及数量", 422)
            approved_qty = body.approved_qty

            # The original transport commits intent and receipt independently.
            # Reload the *same replenishment record* rather than a first purchase.
            def reload():
                current = find(session, accounts, application_id, lock=True)
                return carrier(*current) if current else None

            receipt = create_and_record_local_plan(
                session,
                app,
                actor,
                body.purchase_store_id,
                approved_qty,
                replenishment_reload=reload,
            )
            found = find(session, accounts, application_id, lock=True)
            if not found or found[0].status != "submitted":
                fail("NP_REPLENISHMENT_FINALIZE_CONFLICT", "领星已返回，请核对本地申请，勿重复提交")
            row, registry = found
        row.status = body.decision
        row.approved_qty = approved_qty
        row.reviewed_by = actor
        row.reviewed_at = datetime.now(UTC)
        row.review_reason = body.note.strip()
        NewProductService(session)._event(
            *exact_key(registry),
            "replenishment_" + body.decision,
            actor,
            {
                "application_id": str(row.id),
                "approved_qty": approved_qty,
                "purchase_store_id": body.purchase_store_id
                if body.decision == "approved"
                else None,
                "reason": row.review_reason,
                "lingxing_receipt": receipt,
            },
        )
        session.commit()
        return {"updated": True, "lingxing_receipt": receipt}
    except Exception:
        session.rollback()
        raise


def latest_for_keys(session, accounts, keys):
    if not keys:
        return {}
    stmt = (
        scoped_statement(accounts)
        .where(tuple_(N.source_account_ref, N.store_id, N.item_id).in_(keys))
        .order_by(R.created_at.desc(), R.id.desc())
    )
    # At most one row per identity, resolved by a PostgreSQL DISTINCT ON.
    stmt = (
        stmt.distinct(N.source_account_ref, N.store_id, N.item_id)
        .order_by(None)
        .order_by(N.source_account_ref, N.store_id, N.item_id, R.created_at.desc(), R.id.desc())
    )
    return {
        exact_key(reg): {
            "id": str(row.id),
            "status": row.status,
            "requested_qty": int(row.requested_qty),
            "approved_qty": int(row.approved_qty) if row.approved_qty is not None else None,
        }
        for row, reg in session.execute(stmt)
    }
