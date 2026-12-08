"""Manual note application service: scoped identity, optimistic lock, append-only audit."""

from __future__ import annotations

from app.core.api import ApiError

from . import remark_repository as repository
from .remark_schemas import PerformanceRemarkRead, PerformanceRemarkWrite
from .service import NewProductService


def attach_page(db, data, accounts):
    keys = []
    for row in data["items"]:
        listing = row["listing"]
        key = (listing["source_account_ref"], listing["store_id"], listing["item_id"])
        if key[0] not in accounts:
            raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
        keys.append(key)
    current = repository.latest_page(db, keys)
    for row, key in zip(data["items"], keys, strict=True):
        row["performance_remark"] = repository.view(current.get(key)).model_dump(mode="json")
    return data


def require_tracking_membership(db, source, accounts, key):
    """Use the same exact Listing and enrollment evidence as tracking_read, not SKU.

    No full pool scan or additional list GET is required for a remark write.
    Archived Listing notes remain available; archive state itself is unchanged.
    """
    from .historical_tracking import snapshots as historical_snapshots
    from .tracking_read import _saved_decisions

    history = historical_snapshots(db, accounts, [key])
    NewProductService(db, read_session=source)._listing(
        accounts, *key, **({"historical": history} if history else {})
    )
    saved = _saved_decisions(db, [key]).get(key, {})
    final = saved.get("final_result")
    manual = saved.get("manual_decision")
    decision = final if final in ("打品成功", "打品失败") else manual
    if not (
        key in history
        or int(saved.get("approved_qty") or 0) > 0
        or saved.get("purchase_status") == "approved"
        or decision not in (None, "", "等待开售", "未判定")
    ):
        raise ApiError(
            code="NP_REMARK_NOT_IN_TRACKING", status_code=404, message="商品不在当前打品跟踪范围"
        )


def save(
    db,
    source,
    accounts,
    payload: PerformanceRemarkWrite,
    actor: str,
    request_id: str,
    *,
    tracking_scope: bool = False,
) -> PerformanceRemarkRead:
    key = payload.source_account_ref, payload.store_id, payload.item_id
    if key[0] not in accounts:
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    # Match the selected page's exact Listing boundary. Historical tracking is
    # permitted only when explicitly enrolled, not just by its product tag.
    if tracking_scope:
        require_tracking_membership(db, source, accounts, key)
    else:
        NewProductService(db, read_session=source)._listing(accounts, *key)
    try:
        repository.lock_identity(db, key)
        previous = repository.view(repository.latest_page(db, [key]).get(key))
        if previous.version != payload.expected_version:
            raise ApiError(
                code="NP_REMARK_VERSION_CONFLICT",
                status_code=409,
                message="备注已被其他人修改，请刷新列表后重新编辑",
            )
        if previous.remark == payload.remark:
            db.commit()
            return previous
        row = repository.append_revision(db, key, previous, payload.remark, actor, request_id)
        result = repository.view(row)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
